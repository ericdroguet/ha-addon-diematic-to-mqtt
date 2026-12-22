"""Bounded decision history, isolated from the actuator ownership ledger."""
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3

from heating_journal import timestamp


LIMIT = 512
PERIOD = 300
RETENTION = 86400


def _signature(event):
    decision = event.get("decision") or {}
    key = tuple(decision.get(field) for field in ("action", "reason", "first_veto", "room", "session_phase",
                                                "before_c", "target_c", "evaluation", "retry_after"))
    if decision.get("reason") in ("confirmation_tendance_c", "couverture_des_pieces_incomplete", "incident_danfoss_en_cours"):
        # A stale five-minute sample could overstate the time left or identify the wrong room.
        key += (decision.get("explanation"),)
    trial = event.get("supervised_trial") or {}
    trial_state = [trial.get(k) for k in ("enabled_mode","state","bridge","guard_capable","guard_state","guard_source",
                                          "bridge_ready","arm_expires_at","deadline","return_reason","returned_at",
                                          "operator_stop","stop_at","return_source","stop_durable")]
    return json.dumps([*key, (decision.get("candidate_setting") or {}).get("value"),
                       event.get("confirmation"), trial_state, event.get("open_returns")], sort_keys=True, allow_nan=False)


def record(path, event):
    at = timestamp(event.get("at"))
    if at is None:
        return
    signature = _signature(event)
    payload = json.dumps(event, allow_nan=False, separators=(",", ":"))
    if len(payload.encode("utf-8")) > 65536:
        raise ValueError("Événement chauffage trop volumineux")
    with closing(sqlite3.connect(path, timeout=0.1)) as connection, connection:
        connection.execute("CREATE TABLE IF NOT EXISTS observations "
                           "(at REAL PRIMARY KEY, signature TEXT NOT NULL, payload TEXT NOT NULL)")
        previous = connection.execute("SELECT at,signature FROM observations ORDER BY at DESC LIMIT 1").fetchone()
        if previous and (at <= previous[0] or (signature == previous[1] and at - previous[0] < PERIOD)):
            return
        connection.execute("INSERT INTO observations VALUES (?, ?, ?)", (at, signature, payload))
        connection.execute("DELETE FROM observations WHERE at < ?", (at - RETENTION,))
        connection.execute("DELETE FROM observations WHERE at <= "
                           "(SELECT at FROM observations ORDER BY at DESC LIMIT 1 OFFSET ?)", (LIMIT,))


def _sample(event):
    """Use distinct reports in Celsius and don't carry an old thermostat target over a schedule change."""
    at = timestamp(event["at"])
    rooms = {r["room"]: {} for r in event.get("rooms", []) if isinstance(r.get("room"), str)}
    for sample in event.get("samples", []):
        room = sample.get("room")
        key = sample.get("id")
        value = sample.get("value")
        observed = timestamp(sample.get("at"))
        if (not room or key not in ("room_temperature", "room_target") or sample.get("unit") != "°C"
                or sample.get("origin") != "measured" or observed is None or not 0 <= at-observed <= 900
                or type(value) not in (int, float) or not math.isfinite(value)):
            continue
        rooms.setdefault(room, {})[key] = (value, observed, sample.get("source"))
    return rooms


def with_comfort(events):
    """Sum observed room degree-hours; gaps, programme changes and repeated reports give no area."""
    previous = {}
    previous_at = None
    above = below = covered = missing = 0.0
    for event in events:
        at = timestamp(event["at"])
        rooms = _sample(event)
        if previous_at is not None and at > previous_at:
            elapsed = at - previous_at
            for room in previous.keys() | rooms.keys():
                old, new = previous.get(room, {}), rooms.get(room, {})
                old_temp, new_temp = old.get("room_temperature"), new.get("room_temperature")
                old_goal, new_goal = old.get("room_target"), new.get("room_target")
                if not (old_temp and new_temp and old_goal and new_goal
                        and old_goal[0] == new_goal[0] and old_temp[2] == new_temp[2]
                        and elapsed <= 2*PERIOD
                        and 0 < new_temp[1]-old_temp[1] <= 2*PERIOD):
                    missing += elapsed
                    continue
                # Account for newly covered measurement time, clipped to the event interval.
                start, end = max(previous_at, old_temp[1]), min(at, new_temp[1])
                seconds = max(0, end - start)
                if not seconds:
                    missing += elapsed
                    continue
                slope = (new_temp[0]-old_temp[0])/(new_temp[1]-old_temp[1])
                d0 = old_temp[0]-old_goal[0] + slope*(start-old_temp[1])
                d1 = old_temp[0]-old_goal[0] + slope*(end-old_temp[1])
                for direction in (-1, 1):
                    a, b = direction*d0, direction*d1
                    if min(a, b) < 0 < max(a, b):
                        area = max(a, b)**2 / (2*abs(b-a))
                    else:
                        area = (max(a, 0) + max(b, 0)) / 2
                    if direction > 0:
                        above += area * seconds / 3600
                    else:
                        below += area * seconds / 3600
                covered += seconds
                missing += elapsed - seconds
        if previous_at is not None and covered + missing:
            energy = event.setdefault("energy", {})
            for field, value, unit in (("deficit_degree_hours", below, "°C·h"),
                                       ("excess_degree_hours", above, "°C·h"),
                                       ("observed_duration", covered, "s"),
                                       ("unknown_duration", missing, "s")):
                if covered or unit == "s":
                    energy[field] = {"value": round(value, 4), "unit": unit, "at": at,
                                     "origin": "derived", "confidence": "medium"}
        previous, previous_at = rooms, at
    return events


def with_fuel(events):
    """Expose the change in the estimated fuel index only over a continuous, observed window."""
    first = last = None
    complete = True
    for event in events:
        at = timestamp(event["at"])
        sample = next((s for s in event.get("samples", [])
                       if s.get("id") == "fuel_estimated_total" and s.get("unit") == "L"
                       and s.get("origin") == "estimated"), {})
        value, stamp = sample.get("value"), timestamp(sample.get("at"))
        if (type(value) not in (int, float) or not math.isfinite(value) or value < 0
                or stamp is None or not 0 <= at-stamp <= 600):
            complete = False
            continue
        if first is None:
            first = (value, stamp)
        if last and (stamp < last[1] or value < last[0] or stamp-last[1] > 600
                     or stamp == last[1] and value != last[0]):
            complete = False
        last = (value, stamp)
        energy = event.setdefault("energy", {})
        if complete and stamp > first[1]:
            energy["estimated_litres"] = {"value": round(value-first[0], 4), "at": stamp, "unit": "L",
                                          "origin": "estimated", "confidence": "low"}
        else:
            energy["estimated_litres"] = None
    return events


def local_events(path, as_of=None):
    """Open an existing journal read-only. None means the journal has no observations."""
    path = Path(path)
    if not path.is_file():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.5)) as connection:
        if not connection.execute("SELECT 1 FROM observations LIMIT 1").fetchone():
            return None
        query = "SELECT payload FROM observations"
        params = ()
        if as_of is not None:
            limit = timestamp(as_of)
            if limit is None:
                raise ValueError("Instant de consultation invalide")
            query += " WHERE at <= ?"
            params = (limit,)
        events = [json.loads(row[0]) for row in connection.execute(query + " ORDER BY at", params)]
    return {"schema_version": 1, "events": with_fuel(with_comfort(events))}
