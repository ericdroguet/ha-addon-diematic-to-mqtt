"""Danfoss schedule and room context for offline replay only."""
from datetime import datetime, timedelta
from math import ceil

import circuit_c
import house_control as h
import thermal


def emitter_profiles(inventory):
    """Keep local zone bindings. Do not assign adjoining radiators to a thermostat."""
    if type(inventory.get("schema")) is not int or inventory["schema"] != 1:
        raise ValueError("inventaire incompatible")
    rooms = {}
    for eid, fields in inventory["rooms"].items():
        if eid not in h.DANFOSS or not isinstance(fields, dict):
            raise ValueError("zone inconnue")
        rooms[eid] = {k: fields[k] for k in ("controlled_emitters", "manual_emitters") if k in fields}
    return thermal.validate_profiles({"schema": 1, "rooms": rooms})["rooms"]


def next_comfort(schedule, now):
    local = datetime.fromtimestamp(now, h.PARIS)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    for day in (midnight, midnight + timedelta(days=1)):
        intervals = h.periods_for(schedule, h.DAYS[day.weekday()])
        if intervals is None:
            return None
        for start, _ in intervals:
            wall = day + timedelta(minutes=start)
            stamp = wall.timestamp()
            if stamp > now and datetime.fromtimestamp(stamp, h.PARIS) == wall:
                return stamp
    return None


def outlook(rows, now, profiles, *, include_parent=True, night_rates=None):
    """A valve state or a radiator count alone cannot establish heating power."""
    result = {}
    proof_at, proof = h.modbus_proof(rows, now)
    pump = (proof or {}).get("zone_c_pump") if proof_at is not None and proof_at <= now else None
    for eid in h.danfoss_rooms(include_parent):
        row = h.fresh(rows, eid, now, h.ROOM_REPORT_AGE)
        if not row:
            continue
        plan = h.danfoss_schedule(rows, eid, now)
        attrs = h.a(row)
        current = h.n(attrs.get("current_temperature"))
        target = h.n(attrs.get("at_home_setpoint"))
        if (not plan or plan[1] is None or h.setpoint(row, eid) != plan[1]
                or current is None or not 10 <= current <= 31
                or attrs.get("temperature_unit", "°C") != "°C"):
            continue
        manual = profiles.get(eid, {}).get("manual_emitters")
        emission = "unknown"
        if manual and pump in ("on", "off"):
            emission = "possible" if pump == "on" else "inactive"
        info = result[eid] = dict(manual_emitters=manual, passive_emission=emission,
                                  temperature=current, target=plan[1], protect=False)
        if plan[0] is not None or target is None or not plan[1] < target <= 24:
            continue
        at = next_comfort(attrs["schedule"], now)
        if at is None:
            continue
        deficit = round(max(0., target-current), 3)
        info.update(next_at=at, next_target=target, deficit=deficit,
                    remaining_s=at-now, lead_s=None)
        if not deficit:
            continue
        # The existing inertia model only observes night heating. A rate is
        # indicative and can extend protection, never shorten a trial window.
        heat = (night_rates or {}).get(eid, {}).get("phases", {}).get("heating", {})
        rate = h.n(heat.get("mean_c_per_hour"))
        if heat.get("windows", 0) >= 3 and rate and rate > 0:
            info["lead_s"] = min(circuit_c.MAX_TRIAL_SECONDS, ceil(3600 * deficit / rate))
        info["protect"] = at-now <= max(circuit_c.PROBE_SECONDS, info["lead_s"] or 0)
    return result
