"""Per-room HA publication clocks for the offline Danfoss coordinator."""
from collections import deque

import house_control as h
from circuit_c import COMFORT_WINDOW
from circuit_report_coverage import _reading


class Publications:
    def __init__(self):
        self.times = {}
        self.last = {}
        self.floor = {}

    def check(self, rows, now, record):
        status = {}
        for eid in h.DANFOSS:
            row = rows.get(eid, {})
            reason, at, temp = _reading(row, "head", now)
            attrs = h.a(row)
            value = (temp, attrs.get("temperature"), attrs.get("hvac_action"))
            previous = self.last.get(eid)
            if not reason and attrs.get("temperature_unit", "°C") != "°C":
                reason = "invalid_unit"
            if not reason and previous:
                if at < previous[0]:
                    reason = "regressed_report"
                elif at == previous[0] and value != previous[1]:
                    reason = "conflicting_duplicate"
            if not reason and at <= self.floor.get(eid, float("-inf")):
                reason = "awaiting_new_report"
            times = self.times.setdefault(eid, deque(maxlen=256))
            if record:
                while times and times[0] < now-COMFORT_WINDOW:
                    times.popleft()
                if reason:
                    times.clear()
                    self.floor[eid] = max(now, self.floor.get(eid, now))
                elif not previous or at > previous[0]:
                    times.append(at)
                    self.last[eid] = (at, value)
            status[eid] = dict(issue=reason, reports=len(times),
                               age_s=round(now-at, 1) if at is not None else None,
                               source=row.get("ia_report_source", "last_reported")
                               if row.get("last_reported") else "missing")
        return status
