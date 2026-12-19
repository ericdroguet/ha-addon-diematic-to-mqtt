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
            floor = self.floor.get(eid)
            if reason == "invalid_last_updated" and floor is not None and previous:
                # The missing snapshot may have updated last_updated alone.
                # A cached pre-fault timestamp with unchanged values is unusable but
                # is still part of that outage, never a new measurement.
                reported = h.stamp(row.get("last_reported"))
                updated = h.stamp(row.get("last_updated"))
                cached = (h.n(attrs.get("current_temperature")), *value[1:])
                if (reported >= previous[0] and cached == previous[1] and updated is not None
                        and reported <= updated <= floor):
                    reason = "awaiting_new_report"
            if not reason and attrs.get("temperature_unit", "°C") != "°C":
                reason = "invalid_unit"
            if not reason and previous:
                if at < previous[0]:
                    reason = "regressed_report"
                elif at == previous[0] and value != previous[1]:
                    reason = "conflicting_duplicate"
            if not reason and floor is not None and at <= floor:
                reason = "awaiting_new_report"
            times = self.times.setdefault(eid, deque(maxlen=256))
            if record:
                while times and times[0] < now-COMFORT_WINDOW:
                    times.popleft()
                if reason:
                    times.clear()
                    if reason in ("missing_or_invalid_last_reported", "stale_report", "awaiting_new_report"):
                        self.floor.setdefault(eid, now)
                    else:
                        self.floor[eid] = max(now, self.floor.get(eid, now))
                elif not previous or at > previous[0]:
                    self.floor.pop(eid, None)
                    times.append(at)
                    self.last[eid] = (at, value)
            status[eid] = dict(issue=reason, reports=len(times),
                               age_s=round(now-at, 1) if at is not None else None,
                               source=row.get("ia_report_source", "last_reported")
                               if row.get("last_reported") else "missing")
        return status
