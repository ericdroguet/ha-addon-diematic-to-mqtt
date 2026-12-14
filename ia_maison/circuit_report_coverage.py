"""In-memory publication cadence and temperature comparison for two HA entities.

A pair certifies the timing of observed HA publications. Polling may miss reports
between reads. Neither a new physical acquisition nor thermal performance follows
from last_reported. The benchmark has no control or persistence interface.
"""

from collections import Counter, deque
from datetime import datetime
from math import isfinite
from statistics import median

from circuit_c import COMFORT_WINDOW


PAIR_SKEW = 120
SEPARATION = 6 * 60
RETENTION = 24 * 60 * 60
MAX_POLLS = 4096
MAX_SOURCE_TIMES = 256
SOURCES = ("head", "ambient")


def _timestamp(raw):
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw)
        return parsed.timestamp() if parsed.tzinfo is not None else None
    except (ValueError, OverflowError, OSError):
        return None


def _reading(row, source, now):
    if not isinstance(row, dict) or row.get("state") in (None, "", "unavailable", "unknown"):
        return "unavailable", None, None
    attrs = row.get("attributes")
    if not isinstance(attrs, dict):
        return "invalid_attributes", None, None
    if attrs.get("restored"):
        return "restored", None, None
    reported = _timestamp(row.get("last_reported"))
    if reported is None:
        return "missing_or_invalid_last_reported", None, None
    updated = _timestamp(row.get("last_updated"))
    if updated is None or updated > reported:
        return "invalid_last_updated", None, None
    if reported > now:
        return "future_report", None, None
    if now - reported > COMFORT_WINDOW:
        return "stale_report", None, None
    value = attrs.get("current_temperature") if source == "head" else row["state"]
    try:
        temperature = float(value)
    except (ValueError, TypeError, OverflowError):
        temperature = None
    if temperature is None or not 10 <= temperature <= 31:
        return "invalid_temperature", None, None
    return None, reported, temperature


class _Source:
    def __init__(self):
        self.times = deque(maxlen=MAX_SOURCE_TIMES)
        self.latest = None
        self.temperature = None
        self.floor = None
        self.dropped = None

    def invalidate(self, now):
        self.times.clear()
        self.floor = now
        self.dropped = None

    def observe(self, row, source, now):
        reason, reported, temperature = _reading(row, source, now)
        if reason is None and self.latest is not None:
            if reported < self.latest:
                reason = "regressed_report"
            elif reported == self.latest and temperature != self.temperature:
                reason = "conflicting_duplicate"
        if reason:
            self.invalidate(now)
            return reason, False, False, 0
        while self.times and now - self.times[0] > COMFORT_WINDOW:
            self.times.popleft()
        duplicate = reported == self.latest
        if self.floor is not None and reported <= self.floor:
            return "awaiting_post_fault_report", False, duplicate, 0
        if not duplicate:
            if len(self.times) == self.times.maxlen:
                self.dropped = self.times[0]
            self.times.append(reported)
            self.latest, self.temperature = reported, temperature
        span = self.times[-1] - self.times[0] if self.times else 0
        if span >= SEPARATION:
            reason = "qualified"
        elif self.dropped is not None and now - self.dropped <= COMFORT_WINDOW:
            reason = "sample_capacity"
        else:
            reason = "only_one_report" if len(self.times) <= 1 else "reports_too_close"
        return reason, not duplicate, duplicate, span


class ReportCoverage:
    """Count one observation per distinct, monotonically increasing poll time."""

    def __init__(self):
        self._sources = {source: _Source() for source in SOURCES}
        self._polls = deque(maxlen=MAX_POLLS)
        self._pairs = deque(maxlen=MAX_POLLS)
        self._used = dict.fromkeys(SOURCES)
        self._head_action = "unknown"
        self._last_input = "no_poll"

    def _compare(self, now, head, ambient, head_row, ambient_row):
        # Both publication clocks strictly increase between pairs. Therefore a
        # contradiction for the latest timestamp can affect only the last pair.
        while self._pairs and now - min(self._pairs[0][:2]) >= RETENTION:
            self._pairs.popleft()
        outcomes = (head, ambient)
        for index, name in enumerate(SOURCES):
            if (outcomes[index][0] == "conflicting_duplicate" and self._pairs
                    and self._pairs[-1][index] == self._sources[name].latest):
                self._pairs.pop()
        if head[1]:
            action = head_row["attributes"].get("hvac_action")
            self._head_action = action if action in ("heating", "idle") else "unknown"
        # A valid unchanged row can meet a newly arrived counterpart once.
        # Later publications supersede unmatched older ones; never backfill.
        if any(not (new or duplicate) or reason == "awaiting_post_fault_report"
               for reason, new, duplicate, _ in outcomes):
            return
        local, ambient = self._sources["head"], self._sources["ambient"]
        # Publications still count for clock coverage even if the two numeric
        # values cannot be compared in the control integration's Celsius units.
        ambient_attrs = ambient_row["attributes"]
        units_ok = (head_row["attributes"].get("temperature_unit", "°C") == "°C",
                    ambient_attrs.get("device_class") == "temperature"
                    and ambient_attrs.get("unit_of_measurement") == "°C")
        if not all(units_ok):
            for index, source in enumerate(SOURCES):
                if not units_ok[index]:
                    reported = self._sources[source].latest
                    self._used[source] = reported
                    if self._pairs and self._pairs[-1][index] == reported:
                        self._pairs.pop()
            return
        if (any(self._used[name] == source.latest for name, source in self._sources.items())
            or abs(local.latest - ambient.latest) > PAIR_SKEW):
            return
        self._pairs.append((local.latest, ambient.latest, local.temperature - ambient.temperature,
                            self._head_action))
        self._used = {name: source.latest for name, source in self._sources.items()}

    def observe(self, now, head_row, ambient_row):
        if type(now) not in (int, float) or not isfinite(now):
            self._last_input = "invalid_poll_time"
            return
        if self._polls and now <= self._polls[-1][0]:
            last_poll = self._polls[-1][0]
            self._last_input = "duplicate_poll" if now == last_poll else "regressed_poll"
            if now < last_poll:
                for source in self._sources.values():
                    source.invalidate(last_poll)
            return
        while self._polls and now - self._polls[0][0] >= RETENTION:
            self._polls.popleft()
        head = self._sources["head"].observe(head_row, "head", now)
        ambient = self._sources["ambient"].observe(ambient_row, "ambient", now)
        self._compare(now, head, ambient, head_row, ambient_row)
        self._polls.append((now, head, ambient))
        self._last_input = "observed"

    def status(self):
        """Share aggregate differences and publication counts. Rates are per retained poll."""
        total = len(self._polls)
        sources = {}
        for index, name in enumerate(SOURCES, start=1):
            reasons = Counter(poll[index][0] for poll in self._polls)
            last = self._polls[-1][index] if total else None
            sources[name] = {
                "distinct_reports": sum(poll[index][1] for poll in self._polls),
                "duplicate_reads": sum(poll[index][2] for poll in self._polls),
                "qualified_polls": reasons.pop("qualified", 0),
                "unqualified_polls_by_reason": dict(reasons),
                "last_result": last[0] if last else "no_poll",
                "last_span_seconds": last[3] if last else 0,
            }
        both = sum(head[0] == ambient[0] == "qualified" for _, head, ambient in self._polls)
        def differences(pairs):
            values = [pair[2] for pair in pairs]
            return {"pairs": len(values),
                    "median_signed_c": round(median(values), 3) if values else None,
                    "median_absolute_c": round(median(abs(value) for value in values), 3) if values else None}

        comparison = differences(self._pairs)
        comparison.update(direction="head_minus_ambient", scope="paired_reported_temperatures_only", maximum_skew_seconds=PAIR_SKEW,
                          by_head_action={action: differences(pair for pair in self._pairs if pair[3] == action)
                                          for action in ("heating", "idle", "unknown")})
        return {
            "temperature_comparison": comparison,
            "scope": "observed_ha_publication_times_only",
            "window_seconds": COMFORT_WINDOW, "minimum_separation_seconds": SEPARATION,
            "retention_seconds": RETENTION, "poll_capacity": MAX_POLLS,
            "elapsed_observation_seconds": self._polls[-1][0] - self._polls[0][0] if total else 0,
            "last_input": self._last_input,
            "polls": {"total": total, "both_qualified": both,
                      "both_qualified_fraction": both / total if total else None,
                      "ambient_qualified": sources["ambient"]["qualified_polls"]},
            "sources": sources,
        }
