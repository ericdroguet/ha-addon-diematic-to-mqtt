"""Learn normal Danfoss morning delays from real HA snapshots only."""
from dataclasses import dataclass
from datetime import datetime
import json

import circuit_c
import house_control as h
import shadow_morning_weather as weather
from shadow_schedule import next_comfort


@dataclass(frozen=True)
class _Point:
    reported: float
    updated: float
    goal: float
    temperature: float
    action: str
    deadline: float | None
    programme: tuple


def _reading(rows, eid, now):
    row = rows.get(eid, {})
    attrs = h.a(row)
    temperature, reported = h.icon_report(row, now)
    if reported is None:
        return None
    # A cached pre-handover report must still agree with its own time slot.
    plan = h.danfoss_schedule(rows, eid, reported)
    low = h.n(attrs.get("away_setpoint"))
    high = h.n(attrs.get("at_home_setpoint"))
    action = attrs.get("hvac_action")
    if (not plan or low is None or high is None or not 5 <= low < high <= 24
            or h.setpoint(row, eid) != plan[1] or action not in ("heating", "idle")):
        return None
    for key in (eid, h.DANFOSS[eid]):
        context = rows[key].get("context") or {}
        if (not isinstance(context, dict) or context.get("user_id")
                or context.get("parent_id") or h.a(rows[key]).get("restored")):
            return None
    schedule = attrs["schedule"]
    deadline = next_comfort(schedule, reported) if plan[0] is None else None
    programme = (low, high, json.dumps(schedule, sort_keys=True))
    return _Point(reported, h.stamp(row["last_updated"]), plan[1], temperature,
                  action, deadline, programme)


def _circuit(rows, now):
    at, proof = h.modbus_proof(rows, now)
    if (not proof or at > now or proof.get("restored") or proof.get("hot_water_pump") != "off"
            or proof.get("zone_c_owners") or proof.get("zone_c_pump") not in ("on", "off")):
        return None
    mode = h.state(rows, "select.zone_c_mode")
    if mode not in ("AUTO", "PERM JOUR"):
        return None
    day = h.n(proof.get("zone_c_day", h.fresh(rows, h.DAY, now, 150).get("state")))
    if day is None or (h.DAY in rows and day != h.setpoint(rows[h.DAY], h.DAY)):
        return None
    return day, h.n(proof.get("zone_c_night")), mode


class MorningLog:
    """Only completed observations survive restarts. The worker owns the DB."""

    def __init__(self, db):
        self.db = db
        self.db.execute("""CREATE TABLE IF NOT EXISTS observed_mornings (
            eid TEXT NOT NULL, day TEXT NOT NULL, known_at REAL NOT NULL,
            started REAL NOT NULL, sample TEXT NOT NULL, PRIMARY KEY(eid, day))""")
        self.interrupt()

    def interrupt(self):
        """Discard unfinished measurements on a real intervention or outage."""
        self.previous = {}
        self.pending = {}
        self.forecasts = {}
        self.circuit = None
        self.last_poll = None

    def _step(self, eid, point, now):
        previous = self.previous.pop(eid, None)
        pending = self.pending.pop(eid, None)
        # A first poll after restart can still carry yesterday's last reduced
        # report. It cannot retroactively establish a pre-handover baseline.
        if not point or (not previous and point.deadline and now >= point.deadline):
            return
        self.previous[eid] = point
        if not previous or previous.programme != point.programme:
            return
        if point == previous:
            if pending:
                self.pending[eid] = pending
            return
        if (not 0 < point.reported-previous.reported <= circuit_c.COMFORT_WINDOW
                or point.updated < previous.updated):
            self.previous.pop(eid)
            return
        # A newer heartbeat alone cannot timestamp a setpoint or temperature change.
        if (point.goal, point.temperature) != (previous.goal, previous.temperature):
            if point.updated <= previous.reported:
                self.previous.pop(eid)
                return
        if pending:
            if point.goal != pending["target"] or point.reported-pending["start"] > 8*3600:
                return
            if point.temperature < point.goal:
                self.pending[eid] = pending
            else:
                sample = dict(pending, end=point.updated)
                day = datetime.fromtimestamp(sample["start"], h.PARIS).date().isoformat()
                self.db.execute("INSERT OR IGNORE INTO observed_mornings VALUES (?,?,?,?,?)",
                                (eid, day, now, sample["start"], json.dumps(sample, allow_nan=False)))
            return
        deadline = previous.deadline
        if (deadline is None or not 0 <= point.updated-deadline < 600
                or not 4 <= datetime.fromtimestamp(deadline, h.PARIS).hour < 10
                or previous.goal >= point.goal or point.temperature >= point.goal
                or point.action != "heating"):
            return
        sample = dict(start=point.updated, scheduled=deadline, reduced=previous.goal,
                      target=point.goal, initial=point.temperature)
        forecast = self.forecasts.get(eid)
        if forecast and forecast["deadline"] == deadline:
            sample["weather"] = forecast
        self.pending[eid] = sample

    def observe(self, rows, clean, now):
        if self.last_poll is not None and not 0 < now-self.last_poll <= 180:
            self.interrupt()
        self.last_poll = now
        circuit = _circuit(rows, now)
        if circuit is None or self.circuit != circuit:
            self.previous.clear()
            self.pending.clear()
        self.circuit = circuit
        cutoff = now-30*86400
        with self.db:
            self.db.execute("DELETE FROM observed_mornings WHERE started < ?", (cutoff,))
            for eid in h.DANFOSS:
                point = _reading(rows, eid, now)
                # Same forecast window as the historical replay. A later update
                # or actual weather at arrival must never enter the sample.
                if point and point.deadline and 10800 <= point.deadline-now <= 12600:
                    self.forecasts[eid] = weather.forecast(clean, now, point.deadline)
                if circuit is not None:
                    self._step(eid, point, now)
        history = {eid: [] for eid in h.DANFOSS}
        for eid, sample in self.db.execute(
                "SELECT eid, sample FROM observed_mornings WHERE known_at <= ? ORDER BY started", (now,)):
            if eid in history:
                history[eid].append(json.loads(sample))
        return history
