"""Version 1 read model for a heating decision. Functions consume JSON values only."""
from datetime import datetime, timezone
import math
import re
import heating_trial_status


VERSION = 1
ACTIONS = {"observe", "hold", "veto", "propose", "apply", "confirmed", "restore", "restored", "manual", "unknown"}
ORIGINS = {"measured", "estimated", "derived", "unknown"}
CONFIDENCE = {"unknown", "low", "medium", "high"}
SOURCES = {"danfoss_icon", "thermostatic_head", "thermostat_group", "room_probe", "diematic", "open_meteo", "wilo", "fuel_counter",
           "room_schedule", "thermal_model", "synthetic", "unknown"}
CLOCKS = {"last_reported", "last_updated", "acquired_at", "issued_at", "computed_at", "retrieved_at"}
# Physical meanings and units belong to the schema, not to arbitrary labels in a file.
SERIES = {
    "room_temperature": ("Température ambiante", "°C"), "room_target": ("Cible de la pièce", "°C"),
    "room_head_temperature": ("Température relevée par la tête", "°C"),
    "outside_temperature": ("Température extérieure", "°C"), "circuit_setting": ("Réglage du circuit", "°C"),
    "flow_temperature": ("Température de départ", "°C"), "flow_target": ("Cible de départ", "°C"),
    "burner": ("Marche du brûleur", "0/1"), "fuel_litres": ("Volume mesuré", "L"),
    "fuel_estimated_litres": ("Volume estimé", "L"), "degree_hours": ("Déficit de confort", "°C·h"),
    "deficit_degree_hours": ("Déficit de confort", "°C·h"), "excess_degree_hours": ("Dépassement de confort", "°C·h"),
    "measured_ghi": ("Irradiance mesurée", "W/m²"), "estimated_ghi": ("Irradiance prévue", "W/m²"),
    "observed_duration": ("Durée observée", "s"), "unknown_duration": ("Durée inconnue", "s"),
    "circuit_power": ("Puissance estimée du circuit", "kW"), "room_demand": ("Demande de la tête", "0/1"),
    "fuel_estimated_total": ("Index estimé de fioul", "L"),
}
DECISION_UNITS = {"observed_setting": "°C", "candidate_setting": "°C", "comfort_margin": "°C"}
WEATHER = {"measured_outside": ("°C", {"measured"}), "estimated_outside": ("°C", {"estimated"}),
           "measured_ghi": ("W/m²", {"measured"}), "estimated_ghi": ("W/m²", {"estimated"})}
ENERGY = {"deficit_degree_hours": ("°C·h", {"derived", "estimated"}),
          "excess_degree_hours": ("°C·h", {"derived", "estimated"}),
          "observed_duration": ("s", {"derived", "measured"}), "unknown_duration": ("s", {"derived"}),
          "measured_litres": ("L", {"measured", "derived"}), "estimated_litres": ("L", {"estimated"})}


def timestamp(value):
    """Accept finite Unix seconds or a timezone-aware ISO 8601 instant."""
    try:
        if type(value) in (int, float):
            return datetime.fromtimestamp(value, timezone.utc).timestamp()
        if isinstance(value, str):
            date = datetime.fromisoformat(value)
            if date.tzinfo is not None:
                return date.astimezone(timezone.utc).timestamp()
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")


def _dict(value):
    return value if isinstance(value, dict) else {}


def _rows(value):
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _text(value):
    if isinstance(value, str):
        value = value.replace("\u202f", " ").replace("\u00a0", " ")
    if isinstance(value, str) and 0 < len(value) <= 220 and all(c.isprintable() for c in value):
        return value
    return None


def _room_name(value):
    value = _text(value)
    if value and not re.search(r"\b[a-z_]+\.[a-zA-Z0-9_]+|(?:https?://)|[0-9a-fA-F]{32}", value):
        return value
    return None


def _enum(value, allowed):
    return value if isinstance(value, str) and value in allowed else "unknown"


def _number(value):
    return type(value) in (int, float) and -1e308 <= value <= 1e308 and math.isfinite(value)


def _measurement(raw, unit, event_time, origins=ORIGINS):
    empty = {"value": None, "unit": unit, "origin": "unknown", "confidence": "unknown", "at": None}
    raw = _dict(raw)
    instant = timestamp(raw.get("at", event_time))
    origin = _enum(raw.get("origin"), origins)
    value = raw.get("value")
    if (instant is None or event_time is None or instant > event_time or origin == "unknown"
        or raw.get("unit") != unit or not _number(value) or unit in ("L", "°C·h", "s", "W/m²") and value < 0
        or unit == "L" and origin == "derived" and raw.get("basis") != "counter_delta"
        or unit == "0/1" and value not in (0, 1)):
        return empty
    metric = {"value": value, "unit": unit, "origin": origin, "at": _iso(instant),
              "confidence": _enum(raw.get("confidence"), CONFIDENCE)}
    if unit == "L" and origin == "derived":
        metric["basis"] = "counter_delta"
    for key, allowed in (("source", SOURCES), ("clock", CLOCKS)):
        if _enum(raw.get(key), allowed) != "unknown":
            metric[key] = raw[key]
    if "valid_at" in raw and origin == "estimated":
        valid = timestamp(raw["valid_at"])
        if valid is not None:
            metric["valid_at"] = _iso(valid)
    return metric


def decision_context(row, *, returning=False):
    """Keep the coordinator's public explanation only, never its raw HA context."""
    note = row.get("return_note" if returning else "decision_note")
    return {"explanation": _room_name(note), "alternative": _room_name(row.get("alternative")),
            "retry_after": timestamp(row.get("retry_after"))}


def _decision(raw, at):
    raw = _dict(raw)
    decision = {key: _text(raw.get(key)) for key in ("reason", "first_veto", "resume_condition")}
    for key in ("room", "explanation", "alternative"):
        decision[key] = _room_name(raw.get(key))
    retry = timestamp(raw.get("retry_after"))
    decision["retry_after"] = _iso(retry) if retry is not None and at is not None and retry > at else None
    decision["local"] = raw.get("local") is True
    for key in ("before_c", "target_c", "start_temp", "end_temp"):
        if _number(raw.get(key)):
            decision[key] = raw[key]
    if _reason(raw.get("evaluation")):
        decision["evaluation"] = raw["evaluation"]
    decision["attribution"] = _enum(raw.get("attribution"), {"confirmed", "not_confirmed"})
    decision["session_phase"] = _enum(raw.get("session_phase"), {"idle", "pending", "active", "returning", "attention"})
    decision.update(at=_iso(at) if at is not None else None, action=_enum(raw.get("action"), ACTIONS),
                    confidence=_enum(raw.get("confidence"), CONFIDENCE))
    decision.update({key: _measurement(raw.get(key), unit, at) for key, unit in DECISION_UNITS.items()})
    for key in ("reference_valid_s","reference_unknown_s","reference_cycles"):
        if type(raw.get(key)) is int and 0 <= raw[key] <= 86400:
            decision[key] = raw[key]
    return decision


def _confirmation(raw, at):
    raw = _dict(raw)
    stamp = timestamp(raw.get("command_at"))
    before, target = raw.get("before_c"), raw.get("target_c")
    if (raw.get("status") not in ("applied", "confirmed") or raw.get("kind") not in ("step", "return")
        or stamp is None or stamp > at or not _number(before) or not _number(target)):
        return None
    return {"status": raw["status"], "kind": raw["kind"], "command_at": _iso(stamp),
            "before_c": before, "target_c": target}


def _canonical(value):
    return (isinstance(value, dict) and type(value.get("schema_version")) is int
            and value["schema_version"] == VERSION and isinstance(value.get("events"), list))


def _passive_status(row, status_key, date_key, emission_key, at, require_date):
    status = _enum(row.get(status_key), {"confirmed_present", "confirmed_absent"})
    verified = timestamp(row.get(date_key))
    emission = _enum(row.get(emission_key), {"possible", "inactive"})
    if require_date or row.get(date_key) is not None:
        if verified is None or not 0 < verified <= at or status == "unknown":
            return "unknown", None, "unknown"
        if status != "confirmed_present" or (emission == "possible" and row.get("circuit_pump") != "on"):
            emission = "unknown"
    if (emission == "possible" and status != "confirmed_present"
            or emission == "inactive" and row.get("circuit_pump") != "off"):
        emission = "unknown"
    return status, _iso(verified) if verified is not None else None, emission


def project(journal, *, mode, as_of):
    """Project facts available at the cutoff. Missing measurements and decisions stay unknown."""
    cutoff = timestamp(as_of)
    if (mode not in ("local", "replay") or cutoff is None or not _canonical(journal)
        or journal.get("mode", mode) != mode):
        raise ValueError("journal_version_mode_ou_date_invalide")
    events = []
    for raw in _rows(journal["events"]):
        at = timestamp(raw.get("at"))
        if at is not None and at <= cutoff:
            events.append((at, raw))
    decision = _decision(None, None)
    weather = {key: _measurement(None, unit, None) for key, (unit, _) in WEATHER.items()}
    energy = {key: _measurement(None, unit, None) for key, (unit, _) in ENERGY.items()}
    timeline, curves, rooms, open_returns = [], {}, [], []
    supervised_trial = None
    for at, event in sorted(events, key=lambda item: item[0]):
        # A local snapshot contains the entire set of outstanding returns at capture.
        open_returns = []
        if mode == "local":
            for entry in _rows(event.get("open_returns")):
                opened = timestamp(entry.get("at"))
                room = _room_name(entry.get("room"))
                if room and opened is not None and opened <= at:
                    open_returns.append({"room": room, "at": _iso(opened),
                                         "settings": _room_name(entry.get("settings")),
                                         "explanation": _room_name(entry.get("explanation"))})
        supervised_trial = heating_trial_status.project(
            event.get("supervised_trial"), at, supervised_trial, timestamp=timestamp, iso=_iso)
        raw_decision = event.get("decision")
        decided_at = timestamp(raw_decision.get("at", at)) if isinstance(raw_decision, dict) else None
        if decided_at is not None and decided_at <= at:
            decision = _decision(raw_decision, decided_at)
            item = {key: decision[key] for key in ("at", "action", "reason", "session_phase", "explanation",
                    "alternative", "retry_after", "local", "room", "before_c", "target_c", "start_temp",
                    "end_temp", "evaluation") if key in decision}
            item["origin"] = _enum(event.get("origin"), ORIGINS)
            # A journal replay needs the acquisition cutoff, which can follow the decision.
            item["captured_at"] = _iso(at)
            proof = _confirmation(event.get("confirmation"), decided_at)
            if proof and decision["action"] in ("apply", "confirmed", "restored"):
                item["confirmation"] = proof
            if raw_decision.get("ongoing") is not True:
                timeline.append(item)
        for key, units, result in (("weather", WEATHER, weather), ("energy", ENERGY, energy)):
            section = _dict(event.get(key))
            for name, (unit, allowed) in units.items():
                if name in section:
                    result[name] = _measurement(section[name], unit, at, allowed)
                elif name == "deficit_degree_hours" and "degree_hours" in section:
                    result[name] = _measurement(section["degree_hours"], unit, at, allowed)
        if isinstance(event.get("rooms"), list):
            rooms = []
            for row in _rows(event["rooms"]):
                room = _room_name(row.get("room"))
                if room:
                    inventory, verified, emission = _passive_status(
                        row, "inventory_passive", "inventory_verified_at", "passive_emission", at, mode == "local")
                    circulation, circulation_date, circulation_emission = _passive_status(
                        row, "circulation_inventory", "circulation_verified_at", "circulation_emission", at, True)
                    observed = {key: _measurement(row.get(key), unit, at, {"measured"}) for key, unit in (
                        ("temperature", "°C"), ("head_temperature", "°C"), ("ambient_temperature", "°C"),
                        ("target", "°C"), ("demand", "0/1"))}
                    stamp = timestamp(observed["temperature"]["at"])
                    rooms.append({"room": room, "label": _room_name(row.get("label")) or room,
                                  **observed, "source_age_s": round(cutoff-stamp, 1) if stamp is not None else None,
                                  "comfort_margin": _measurement(row.get("comfort_margin"), "°C", at),
                                  "confidence": _enum(row.get("confidence"), CONFIDENCE),
                                  "inventory_passive": inventory, "passive_emission": emission,
                                  "inventory_verified_at": verified, "circulation_inventory": circulation,
                                  "circulation_verified_at": circulation_date,
                                  "circulation_emission": circulation_emission,
                                  "local_demand": _enum(row.get("local_demand"), {"heating", "idle"})})
        for sample in _rows(event.get("samples")):
            name = sample.get("id")
            if not isinstance(name, str) or name not in SERIES:
                continue
            label, unit = SERIES[name]
            allowed = {"fuel_litres": {"measured", "derived"}, "fuel_estimated_litres": {"estimated"},
                       "circuit_power": {"estimated"}, "fuel_estimated_total": {"estimated"},
                       "measured_ghi": {"measured"}, "estimated_ghi": {"estimated"}}.get(name, ORIGINS)
            room = _room_name(sample.get("room"))
            if sample.get("room") is not None and room is None:
                continue
            point = _measurement(sample, unit, at, allowed)
            gap_at = timestamp(sample.get("at"))
            gap = ("value" in sample and sample["value"] is None and sample.get("unit") == unit
                   and gap_at is not None and gap_at <= at)
            if point["value"] is None and not gap:
                continue
            curve = curves.setdefault((name, room), {"id": name, "room": room, "label": label,
                                                      "unit": unit, "points": {}, "gaps": set()})
            if gap:
                curve["gaps"].add(_iso(gap_at))
            else:
                curve["points"][point["at"]] = {key: value for key, value in point.items() if key != "unit"}
    series = []
    for curve in curves.values():
        points = sorted(curve["points"].values(), key=lambda p: timestamp(p["at"]))
        series.append({**curve, "points": points, "gaps": sorted(curve["gaps"], key=timestamp)})
    energy["degree_hours"] = energy["deficit_degree_hours"].copy()
    return {"schema_version": VERSION, "mode": mode, "as_of": _iso(cutoff), "decision": decision,
            "rooms": rooms, "weather": weather, "energy": energy, "timeline": timeline, "curves": series,
            "supervised_trial": supervised_trial, "open_returns": open_returns}


# The previous candidate persisted an action reason and a few measured numbers,
# but no comparable volume in litres. In particular, rates in L/h are not volumes.
_ACTION_FOR_REASON = {
    "intention_palier_circuit": "propose", "palier_circuit_confirme_modbus": "confirmed",
    "palier_circuit_conserve": "hold", "repli_circuit_confirme": "restored",
}
_RESUME = {
    "nouveau_releve_icon_attendu": "Attendre un relevé Icon publié après l’interruption.",
    "variation_icon_a_confirmer": "Variation Icon inhabituelle. Attendre des relevés stables sur six minutes.",
    "deux_rapports_ambiants_attendus": "Attendre deux rapports ambiants indépendants suffisamment espacés.",
    "source_ambiante_indisponible": "Attendre que la sonde ambiante soit de nouveau qualifiée.",
    "preuve_debit_wilo_non_confirmee": "Attendre une preuve de débit Wilo qualifiée.",
    "deficit_source_ambiante_interdit_la_baisse": "Réévaluer la baisse lorsque la cible ambiante sera atteinte.",
}


def _reason(value):
    return value if isinstance(value, str) and re.fullmatch(r"[a-z][a-z_0-9]{1,119}", value) else None


def _datum(value, unit, origin, stamp):
    return {"value": value, "unit": unit, "origin": origin, "confidence": "unknown", "at": stamp}


def from_candidate(data):
    """Read only supported fields from a V3 or earlier house_control record in memory."""
    data = _dict(data)
    if _canonical(data.get("heating_journal_v3")) and data["heating_journal_v3"].get("mode", "local") == "local":
        return data["heating_journal_v3"]
    events = []
    traced_at = set()
    for row in _rows(data.get("circuit_decision_history")):
        at, reason = timestamp(row.get("at")), _reason(row.get("reason"))
        if at is None or reason is None:
            continue
        traced_at.add(at)
        action = _ACTION_FOR_REASON.get(reason, "restore" if row.get("phase") == "returning"
                                        else "veto" if reason in _RESUME else "observe")
        decision = {**decision_context(row), "reason": reason, "action": action, "first_veto": reason if action == "veto" else None,
                    "resume_condition": _RESUME.get(reason), "confidence": "unknown"}
        samples = []
        for field, key, origin in (("candidate_c", "candidate_setting", "derived"),
                                   ("observed_setting_c", "observed_setting", "measured")):
            if _number(row.get(field)):
                decision[key] = _datum(row[field], "°C", origin, at)
        if "observed_setting" in decision:
            samples.append({"id": "circuit_setting", **decision["observed_setting"]})
        age, temp, goal = row.get("source_age_s"), row.get("temperature_c"), row.get("goal_c")
        if _number(goal):
            samples.append({"id": "room_target", "room": "Salon TV", **_datum(goal, "°C", "measured", at)})
        if row.get("source_status") == "confirmee" and _number(age) and age >= 0 and _number(temp):
            measured_at = at-age
            samples.append({"id": "room_temperature", "room": "Salon TV", **_datum(temp, "°C", "measured", measured_at)})
            if _number(goal):
                decision["comfort_margin"] = _datum(round(temp-goal, 3), "°C", "derived", at)
        rooms = [{"room": "Salon TV", "comfort_margin": decision["comfort_margin"]}] if "comfort_margin" in decision else []
        events.append({"at": at, "origin": "derived", "decision": decision, "rooms": rooms, "samples": samples})
    for row in _rows(data.get("events")):
        at, reason = timestamp(row.get("at")), _reason(row.get("event"))
        if (at is None or at in traced_at or reason not in _ACTION_FOR_REASON
            or row.get("zone") not in ("number.zone_c_temp_day", "number.zone_c_temp_night")):
            continue
        context = decision_context(row, returning=reason == "repli_circuit_confirme")
        events.append({"at": at, "origin": "derived", "decision": {
            "action": _ACTION_FOR_REASON[reason], "reason": reason, **context}})
    result = _dict(_dict(_dict(data.get("circuit_c")).get("day")).get("validated"))
    at = timestamp(result.get("at"))
    deficits = _dict(result.get("confort_deficit_degres_heures"))
    if at is not None and deficits and all(_number(v) and v >= 0 for v in deficits.values()):
        events.append({"at": at, "energy": {"degree_hours": _datum(sum(deficits.values()), "°C·h", "derived", at)}})
    return {"schema_version": VERSION, "events": events}
