"""Build passive heating observations from the current in-memory snapshot."""

import json
import math
from pathlib import Path
import re
from datetime import datetime

import hydraulic
import weather_forecast
from wilo_flow_proof import read_proof


ROOM_MAX_AGE = 900
MAX_PAIR_SKEW = 120
OUTDOOR = "sensor.ext_temp"
# Labels for known room types. Occupants' names and arbitrary friendly names
# never leave the controller registry.
ROOM_LABELS = {"entree": "Entrée", "cuisine_2": "Cuisine", "sejour": "Séjour",
               "salon_tv": "Salon TV", "buanderie": "Buanderie", "bureau": "Bureau",
               "chambre_invite": "Chambre d’amis", "chambre_valeric": "Chambre Valéric", "chambre_radiateurs_eve": "Chambre (groupe Ève)"}


def room_label(eid, index):
    slug = eid.removeprefix("climate.")
    if slug in ROOM_LABELS:
        return ROOM_LABELS[slug]
    if slug.startswith("chambre_"):
        return f"Chambre {index:02}"
    if slug.startswith("sdb_"):
        return "Salle de bains"
    return f"Pièce {index:02}"


def number(value, low, high):
    if isinstance(value, bool):
        return None
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if low <= v <= high else None


def stamp(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.timestamp() if parsed.tzinfo is not None else None
    except (ValueError, OverflowError, OSError):
        return None


INVENTORY_BYTES = 16 * 1024
INVENTORY_ZONES = 64
INVENTORY_STATUS = ("confirmed_present", "confirmed_absent")


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate inventory field")
        result[key] = value
    return result


def load_passive_inventory(path, now):
    """Read a bounded local inventory; retain only dated operator confirmations."""
    path = Path(path)
    try:
        if path.is_symlink() or not path.is_file():
            return {}
        with path.open("rb") as stream:
            raw = stream.read(INVENTORY_BYTES + 1)
        if len(raw) > INVENTORY_BYTES:
            return {}
        doc = json.loads(raw, object_pairs_hook=_unique_keys)
    except (OSError, ValueError, RecursionError):
        return {}
    if (not isinstance(doc, dict) or set(doc) != {"schema", "zones"}
            or type(doc["schema"]) is not int or doc["schema"] != 1
            or not isinstance(doc["zones"], list) or len(doc["zones"]) > INVENTORY_ZONES):
        return {}
    inventory = {}
    for zone in doc["zones"]:
        if not isinstance(zone, dict):
            continue
        room, location = zone.get("room"), zone.get("location")
        if (not isinstance(room, str) or not re.fullmatch(r"room_(?:0[1-9]|[1-9][0-9])", room)
                or location not in ("room", "circulation")):
            continue
        key = (room, location)
        at = stamp(zone.get("verified_at"))
        if (key in inventory or set(zone) != {"room", "location", "status", "verified_at"}
                or zone.get("status") not in INVENTORY_STATUS or at is None or not 0 < at <= now):
            inventory[key] = None
        else:
            inventory[key] = (zone["status"], at)
    return {key: entry for key, entry in inventory.items() if entry}


def _passive_evidence(inventory, room, location, pump, now):
    entry = inventory.get((room, location)) if isinstance(inventory, dict) else None
    if not isinstance(entry, tuple) or len(entry) != 2:
        return "unknown", None, "unknown"
    status, at = entry
    if status not in INVENTORY_STATUS or type(at) not in (float, int) or not 0 < at <= now:
        return "unknown", None, "unknown"
    emission = "unknown"
    if status == "confirmed_present":
        # This describes possible supply by the circuit, not measured radiator heat.
        emission = {"on": "possible", "off": "inactive"}.get(pump, "unknown")
    return status, at, emission


def reading(value, unit, at, source, clock, *, origin="measured", confidence="medium"):
    if value is None or at is None:
        return None
    return {"value": value, "unit": unit, "at": at, "source": source,
            "clock": clock, "origin": origin, "confidence": confidence}


def state_clock(row, now, max_age):
    """last_updated only attests a state change, never a new device acquisition."""
    if not isinstance(row, dict) or row.get("state") in (None, "", "unavailable", "unknown"):
        return None, None
    attrs = row.get("attributes")
    if not isinstance(attrs, dict) or attrs.get("restored"):
        return None, None
    reported, updated = stamp(row.get("last_reported")), stamp(row.get("last_updated"))
    if "last_reported" in row:
        if reported is None or ("last_updated" in row and (updated is None or updated > reported)):
            return None, None
        at, clock = reported, "last_reported"
    else:
        at, clock = updated, "last_updated"
    return (at, clock) if at is not None and 0 <= now - at <= max_age else (None, None)


def state_reading(row, field, source, unit, now, max_age, low, high, *, climate=False):
    at, clock = state_clock(row, now, max_age)
    if at is None:
        return None
    attrs = row["attributes"]
    # Native thermostat bindings expose HA climate attributes in the installation's
    # Celsius convention. An explicit conflicting unit is never interpreted as °C.
    if climate:
        if any(attrs[k] != unit for k in ("temperature_unit", "unit_of_measurement") if k in attrs):
            return None
    elif attrs.get("unit_of_measurement") != unit:
        return None
    value = row["state"] if field == "state" else attrs.get(field)
    confidence = "medium" if clock == "last_reported" else "low"
    return reading(number(value, low, high), unit, at, source, clock, confidence=confidence)


def sample(samples, key, measurement, room=None):
    if measurement is not None:
        item = {"id": key, **measurement}
        if room:
            item["room"] = room
        samples.append(item)


def room_data(key, label, head, probe, use_probe, pump, now, samples, source):
    head_temp = state_reading(head, "current_temperature", source, "°C", now,
                              ROOM_MAX_AGE, 5, 40, climate=True)
    goal = state_reading(head, "temperature", source, "°C", now,
                         ROOM_MAX_AGE, 5, 35, climate=True)
    ambient = None
    if source == "danfoss_icon":
        # The same climate report provides the room reading and target.
        # It is not a second, independent measurement from a radiator head.
        ambient, head_temp = head_temp, None
    elif isinstance(probe, dict) and isinstance(probe.get("attributes"), dict) and probe["attributes"].get("device_class") == "temperature":
        ambient = state_reading(probe, "state", "room_probe", "°C", now, ROOM_MAX_AGE, 5, 40)
    temperature = ambient if use_probe else head_temp
    at, clock = state_clock(head, now, ROOM_MAX_AGE)
    action = head["attributes"].get("hvac_action") if at is not None else None
    if action not in ("heating", "idle"):
        action = "unknown"
    demand = None if action == "unknown" else reading(int(action == "heating"), "0/1", at,
        source, clock, confidence="medium" if clock == "last_reported" else "low")
    margin = None
    if temperature and goal and abs(temperature["at"] - goal["at"]) <= MAX_PAIR_SKEW:
        margin = reading(round(temperature["value"] - goal["value"], 3), "°C",
                         max(temperature["at"], goal["at"]), temperature["source"], "computed_at",
                         origin="derived", confidence=min((temperature["confidence"], goal["confidence"]),
                                                          key=("low", "medium", "high").index))
        margin.update(temperature_at=temperature["at"], target_at=goal["at"])
    sample(samples, "room_temperature", temperature, key)
    sample(samples, "room_target", goal, key)
    sample(samples, "room_demand", demand, key)
    return {"room": key, "label": label, "temperature": temperature, "head_temperature": head_temp,
            "ambient_temperature": ambient, "target": goal, "demand": demand,
            "local_demand": action, "comfort_margin": margin,
            "confidence": margin["confidence"] if margin else "unknown",
            "inventory_passive": "unknown", "passive_emission": "unknown", "circuit_pump": pump}


def forecast(clean_rows, now):
    """Use the forecast's retrieval time and its native hourly validity."""
    valid_at = math.ceil(now / 3600) * 3600
    try:
        wx = weather_forecast.sample(clean_rows, now, valid_at)
    except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
        return None, None
    if not wx:
        return None, None
    out = []
    for name, unit, low, high in (("temp", "°C", -40, 55), ("ghi", "W/m²", 0, 1500)):
        point = reading(number(wx.get(name), low, high), unit, wx["retrieved_at"], "open_meteo",
                        "retrieved_at", origin="estimated")
        if point:
            point["valid_at"] = wx["ghi_hour_ending"] if name == "ghi" else wx["t"]
        out.append(point)
    return tuple(out)


def circuit_power(rows, house, now):
    """Whole-circuit thermal estimate: FC4 flow and both contemporaneous contact temperatures."""
    flow = read_proof(rows, now)
    if flow is None:
        return None
    supply, ret = [state_reading(rows.get(eid), "state", "unknown", "°C", now, 180, 0, 95)
                   for eid in (hydraulic.D, hydraulic.R)]
    if not supply or not ret:
        return None
    times = (flow.acquired_at, supply["at"], ret["at"])
    delta = supply["value"] - ret["value"]
    if max(times) - min(times) > MAX_PAIR_SKEW or not -20 <= delta <= 35:
        return None
    if not house.wilo_data(rows, now).get("valid"):
        return None
    power = reading(round(1.163 * flow.value * delta, 3), "kW", max(times), "wilo", "computed_at",
                    origin="estimated", confidence="low")
    power["oldest_input_at"] = min(times)
    return power


def capture(rows, report, data, now, *, house, ambient_enabled, clean_rows=None, passive_inventory=None, valeric_danfoss=False, salon_icon_mode=False):
    """No reads or writes, no executable action, no room or entity IDs from HA in the event."""
    # All live evidence is taken from raw, time-stamped source states. Reports
    # and controller journals may describe older cycles or proposed actions.
    samples = []
    proof_row = rows.get(house.PROOF)
    proof_at, p = house.modbus_proof(rows, now) if isinstance(proof_row, dict) else (None, None)
    if (proof_at is None or proof_at > now or not isinstance(p, dict) or p.get("restored")
            or not isinstance(proof_row.get("attributes"), dict)):
        proof_at, p = None, {}
    def register(field, unit, low, high):
        return reading(number(p.get(field), low, high), unit, proof_at, "diematic", "acquired_at",
                       confidence="high")
    outside = register("ext_temp", "°C", -40, 55) or state_reading(
        rows.get(OUTDOOR), "state", "diematic", "°C", now, 1800, -40, 55)
    sample(samples, "outside_temperature", outside)
    sample(samples, "flow_temperature", register("zone_c_departure_temp", "°C", 0, 110))
    sample(samples, "flow_target", register("zone_c_target_temp", "°C", 0, 110))
    regime = p.get("zone_c_native_regime")
    if regime in ("day", "night"):
        sample(samples, "circuit_setting", register("zone_c_" + regime, "°C", 5, 30))
    stages = (p.get("burner_stage1_command"), p.get("burner_stage2_command"))
    if all(stage in ("on", "off") for stage in stages):
        sample(samples, "burner", reading(int("on" in stages), "0/1", proof_at, "diematic",
                                         "acquired_at", confidence="high"))
    power = circuit_power(rows, house, now)
    sample(samples, "circuit_power", power)
    estimated_fuel = state_reading(rows.get(house.FUEL_TOTAL), "state", "fuel_counter", "L", now, 600, 0, 1e9)
    if estimated_fuel:
        estimated_fuel.update(origin="estimated", confidence="low")
        sample(samples, "fuel_estimated_total", estimated_fuel)
    pump = p.get("zone_c_pump")
    pump = pump if pump in ("on", "off") else "unknown"
    rooms = []
    grouped = not valeric_danfoss and (data.get("circuit_eve_expected") is True or house.circuit_eve_present(rows))
    observed_zones = tuple(eid for eid in house.DANFOSS if valeric_danfoss or eid != getattr(house, "VALERIC", None))
    group_ok = False
    if grouped:
        observed_zones += (house.EVE,)
        # Use the controller's exact native schedule and synchronization checks.
        protected, _ = house.circuit_rooms(rows, now, {}, expect_eve=True)
        group_ok = house.EVE in protected and all(
            state_clock(rows.get(eid), now, ROOM_MAX_AGE)[0] is not None
            for eid in (house.EVE, house.LEAD, house.FOLLOWER))
    for index, eid in enumerate(observed_zones, 1):
        is_salon = eid == house.SALON
        is_group = eid == house.EVE
        head = rows.get(eid) if not is_group or group_ok else None
        icon = is_salon and salon_icon_mode
        room = room_data(f"room_{index:02}", room_label(eid, index), head,
                         rows.get(house.SALON_PROBE) if is_salon and not icon else None,
                         is_salon and (ambient_enabled or icon), pump, now, samples,
                         "danfoss_icon" if icon else "thermostat_group" if is_group else "thermostatic_head")
        room["reference_room"] = is_salon
        room["inventory_passive"], room["inventory_verified_at"], room["passive_emission"] = _passive_evidence(
            passive_inventory, room["room"], "room", pump, now)
        room["circulation_inventory"], room["circulation_verified_at"], room["circulation_emission"] = _passive_evidence(
            passive_inventory, room["room"], "circulation", pump, now)
        rooms.append(room)
    expected, ghi = forecast(clean_rows or {}, now)
    return {"at": now, "origin": "derived", "decision": None, "rooms": rooms, "samples": samples,
            "weather": {"measured_outside": outside, "estimated_outside": expected,
                        "measured_ghi": None, "estimated_ghi": ghi},
            "energy": {"circuit_power": power, "measured_litres": None, "estimated_litres": None,
                       "degree_hours": None, "deficit_degree_hours": None, "excess_degree_hours": None,
                       "observed_duration": None, "unknown_duration": None}}
