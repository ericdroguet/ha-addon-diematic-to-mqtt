"""Reconcile confirmed fuel-input intervals for one secondary site."""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from math import fsum, isfinite
from pathlib import Path
import re
import sqlite3
from zoneinfo import ZoneInfo


PARIS = ZoneInfo("Europe/Paris")
ONE_DAY = timedelta(days=1)
SOURCE_STATES = {"ok", "unavailable", "reauth_required", "rate_limited", "unverified"}


def instant(value):
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("An explicit UTC offset is required")
    return parsed.astimezone(timezone.utc)


def number(value, *, minimum=0):
    if type(value) not in (int, float) or not isfinite(value) or value < minimum:
        raise ValueError("Invalid numeric value")
    return float(value)


def alias(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", value):
        raise ValueError("Invalid local alias")
    return value


def midnight(day, zone):
    return datetime.combine(day, time.min, zone).astimezone(timezone.utc)


@dataclass(frozen=True)
class Config:
    site: str
    source: str
    day_zone: str
    anchor: str
    initial_l: float
    kwh_per_l: float
    order_l: float
    critical_l: float
    reserve_l: float
    alert_days: float
    average_days: int
    publication_delay_hours: float
    max_age_hours: float

    def __post_init__(self):
        if not alias(self.site).startswith("secondary-") or self.site == "secondary-":
            raise ValueError("A secondary site alias is required")
        alias(self.source)
        if self.day_zone not in {"Europe/Paris", "UTC"}:
            raise ValueError("Unverified source calendar")
        instant(self.anchor)
        for value in (self.initial_l, self.order_l, self.critical_l, self.reserve_l,
                      self.alert_days, self.publication_delay_hours):
            number(value)
        number(self.kwh_per_l, minimum=0.01)
        number(self.max_age_hours, minimum=0.01)
        if self.critical_l > self.order_l:
            raise ValueError("Critical threshold exceeds order threshold")
        if type(self.average_days) is not int or not 1 <= self.average_days <= 366:
            raise ValueError("Invalid rolling window")

    @property
    def zone(self):
        return ZoneInfo(self.day_zone)

    @property
    def start(self):
        return instant(self.anchor)


SCHEMA = """
CREATE TABLE IF NOT EXISTS binding (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    site TEXT NOT NULL, source TEXT NOT NULL, zone TEXT NOT NULL,
    anchor TEXT NOT NULL, initial_l REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS daily (
    day TEXT NOT NULL, start TEXT NOT NULL, observed TEXT NOT NULL,
    heating REAL, dhw REAL, PRIMARY KEY (day, start)
);
CREATE TABLE IF NOT EXISTS deliveries (
    id TEXT PRIMARY KEY, at TEXT NOT NULL, litres REAL NOT NULL, UNIQUE (at, litres)
);
CREATE TABLE IF NOT EXISTS source_state (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    observed TEXT NOT NULL, status TEXT NOT NULL, retry_at TEXT
);
"""


class Ledger:
    def __init__(self, path, config, *, read_only=False):
        self.path = Path(path).resolve()
        self.config = config
        self.read_only = read_only
        with self._transaction(write=not read_only, schema=not read_only):
            pass

    @contextmanager
    def _transaction(self, *, write=True, schema=False):
        uri = self.path.as_uri() + ("?mode=ro" if not write else "?mode=rwc")
        if write and self.read_only:
            raise ValueError("This ledger is read-only")
        db = sqlite3.connect(uri, uri=True, isolation_level=None)
        try:
            if schema:
                db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            cfg = self.config
            identity = (cfg.site, cfg.source, cfg.day_zone, cfg.start.isoformat(), cfg.initial_l)
            if schema:
                db.execute("INSERT OR IGNORE INTO binding VALUES (1, ?, ?, ?, ?, ?)", identity)
            actual = db.execute("SELECT site, source, zone, anchor, initial_l FROM binding").fetchone()
            if actual != identity:
                raise ValueError("Ledger belongs to a different configuration")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def _check_source(self, site, source):
        if (site, source) != (self.config.site, self.config.source):
            raise ValueError("Input belongs to a different site or source")

    def _history_rows(self, readings, observed, zone):
        seen = set()
        for row in readings:
            if set(row) != {"day", "start", "end", "heating_kwh", "dhw_kwh", "zero_confirmed"}:
                raise ValueError("Unexpected history fields")
            day = date.fromisoformat(row["day"])
            start, end = instant(row["start"]), instant(row["end"])
            beginning = midnight(day, zone)
            if end != midnight(day + ONE_DAY, zone) or end > observed:
                raise ValueError("History interval is still open or uses a different calendar")
            if start != beginning and not (beginning < start < end and start == self.config.start):
                raise ValueError("Only a full day or the measured post-anchor interval is supported")
            confirmed = row["zero_confirmed"]
            if type(confirmed) is not bool:
                raise ValueError("Invalid zero confirmation")
            values = []
            for key in ("heating_kwh", "dhw_kwh"):
                raw = row[key]
                value = None if raw is None else number(raw)
                values.append(None if value == 0 and not confirmed else value)
            key = day.isoformat(), start.isoformat()
            if key in seen:
                raise ValueError("Repeated history interval in the same import")
            seen.add(key)
            yield (*key, observed.isoformat(), *values)

    def import_history(self, *, site, source, observed_at, status, now,
                       basis=None, day_zone=None, readings=(), retry_at=None):
        self._check_source(site, source)
        observed = instant(observed_at)
        if status not in SOURCE_STATES or observed > now:
            raise ValueError("Invalid source status or time")
        if status == "ok":
            if (basis, day_zone) != ("oil_input_kwh", self.config.day_zone) or not readings:
                raise ValueError("Confirmed fuel input, source calendar and history are required")
        elif readings or basis is not None or day_zone is not None:
            raise ValueError("A failed read cannot carry consumption")
        retry = instant(retry_at) if retry_at is not None else None
        if retry is not None and (status != "rate_limited" or retry <= observed):
            raise ValueError("Invalid retry time")

        with self._transaction() as db:
            for day, start, stamp, heating, dhw in self._history_rows(
                    readings, observed, self.config.zone):
                previous = db.execute(
                    "SELECT observed, heating, dhw FROM daily WHERE day = ? AND start = ?",
                    (day, start),
                ).fetchone()
                if previous and previous[0] == stamp and previous[1:] != (heating, dhw):
                    raise ValueError("Conflicting history revisions at the same time")
                db.execute(
                    """INSERT INTO daily VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT(day, start) DO UPDATE SET
                         observed = excluded.observed, heating = excluded.heating, dhw = excluded.dhw
                       WHERE excluded.observed > daily.observed""",
                    (day, start, stamp, heating, dhw),
                )
            state = (observed.isoformat(), status, retry.isoformat() if retry else None)
            previous = db.execute("SELECT observed, status, retry_at FROM source_state").fetchone()
            if previous and previous[0] == state[0] and previous != state:
                raise ValueError("Conflicting source statuses at the same time")
            db.execute(
                """INSERT INTO source_state VALUES (1, ?, ?, ?)
                   ON CONFLICT(singleton) DO UPDATE SET observed = excluded.observed,
                     status = excluded.status, retry_at = excluded.retry_at
                   WHERE excluded.observed > source_state.observed""",
                state,
            )

    def add_delivery(self, *, site, source, delivery_id, at, litres, now):
        self._check_source(site, source)
        stamp = instant(at)
        if not self.config.start < stamp <= now:
            raise ValueError("Delivery must be after the anchor and already received")
        row = (alias(delivery_id), stamp.isoformat(), number(litres, minimum=0.01))
        with self._transaction() as db:
            existing = db.execute("SELECT * FROM deliveries WHERE id = ?", (row[0],)).fetchone()
            if existing is not None and existing != row:
                raise ValueError("Existing delivery ID has different values")
            db.execute("INSERT INTO deliveries VALUES (?, ?, ?) ON CONFLICT(id) DO NOTHING", row)

    def report(self, now):
        cfg = self.config
        zone = cfg.zone
        end = (now - timedelta(hours=cfg.publication_delay_hours)).astimezone(zone).date()
        target = midnight(end, zone)
        anchor_day = cfg.start.astimezone(zone).date()
        last_day = end - ONE_DAY
        month_start = last_day.replace(day=1)
        year_start = last_day.replace(month=1, day=1)
        with self._transaction(write=False) as db:
            rows = db.execute(
                "SELECT day, start, heating, dhw FROM daily WHERE day >= ? AND day < ?",
                (min(anchor_day, year_start, end - ONE_DAY * cfg.average_days).isoformat(),
                 end.isoformat()),
            )
            daily = {(day, start): (heating, dhw) for day, start, heating, dhw in rows}
            deliveries = db.execute("SELECT * FROM deliveries ORDER BY at, id").fetchall()
            last = db.execute("SELECT observed, status, retry_at FROM source_state").fetchone()
        daily_report = self._period(daily, last_day, end)
        month_report = self._period(daily, month_start, end)
        year_report = self._period(daily, year_start, end)
        accounted = self._period(daily, anchor_day, max(anchor_day, end), anchor=cfg.start)
        recent_start = end - ONE_DAY * cfg.average_days
        average = self._period(daily, recent_start, end) if midnight(recent_start, zone) >= cfg.start else None

        observation = instant(last[0]) if last else None
        age = (now - observation).total_seconds() / 3600 if observation else None
        fresh = bool(last and last[1] == "ok" and 0 <= age <= cfg.max_age_hours)
        cutoff, lower, upper = self._balance(daily, anchor_day, end, deliveries)
        stock_state = "unavailable"
        if cutoff is not None:
            stock_state = "current" if fresh and cutoff == target else "stale"
        rolling_l_per_day = None
        if stock_state == "current" and average and average["total_l"] is not None:
            rolling_l_per_day = average["total_l"] / cfg.average_days
        autonomy = order_days = None
        if lower is not None and lower >= 0 and rolling_l_per_day:
            autonomy = max(0, lower - cfg.reserve_l) / rolling_l_per_day
            order_days = max(0, lower - cfg.order_l) / rolling_l_per_day
        alerts = []
        if stock_state != "current":
            alerts.append("data_unavailable")
        if lower is not None:
            if lower < 0:
                alerts.append("negative_balance")
            if lower <= cfg.critical_l:
                alerts.append("critical_stock")
            elif lower <= cfg.order_l:
                alerts.append("order_threshold")
        if autonomy is not None and autonomy <= cfg.alert_days:
            alerts.append("low_autonomy")
        quality = "estimated" if lower != upper else "ok"
        if stock_state != "current" or "negative_balance" in alerts:
            quality = "degraded"
        return {
            "site": cfg.site,
            "source": cfg.source,
            "day_zone": cfg.day_zone,
            "stock_as_of": cutoff.astimezone(PARIS).isoformat() if cutoff is not None else None,
            "target_stock_as_of": target.astimezone(PARIS).isoformat(),
            "stock_state": stock_state,
            "stock_basis": None if lower is None else ("opening_day_range" if lower != upper else "covered"),
            "estimated_stock_l": round(lower, 3) if lower is not None and lower == upper else None,
            "estimated_stock_low_l": round(lower, 3) if lower is not None else None,
            "estimated_stock_high_l": round(upper, 3) if upper is not None else None,
            "estimated_days_to_reserve": round(autonomy, 2) if autonomy is not None else None,
            "estimated_days_to_order": round(order_days, 2) if order_days is not None else None,
            "kwh_per_l_assumption": cfg.kwh_per_l,
            "average_days": cfg.average_days,
            "rolling_l_per_day": rolling_l_per_day,
            "daily": daily_report,
            "monthly": month_report,
            "annual": year_report,
            "stock_coverage": accounted,
            "deliveries": [{"id": uid, "at": instant(at).astimezone(PARIS).isoformat(), "litres": litres,
                            "accounted": cutoff is not None and instant(at) <= cutoff} for uid, at, litres in deliveries
                           if instant(at) <= now],
            "quality": quality,
            "source_status": last[1] if last else "unavailable",
            "observed_at": last[0] if last else None,
            "retry_at": last[2] if last else None,
            "age_hours": round(age, 2) if age is not None else None,
            "alerts": alerts,
        }

    def _balance(self, daily, first, end, deliveries):
        cfg = self.config
        zone = cfg.zone
        anchor = cfg.start
        if midnight(end, zone) < anchor:
            return None, None, None

        cutoff_day = first
        consumed = []
        opening_day_uncertainty = 0
        while cutoff_day < end:
            day_start = midnight(cutoff_day, zone)
            start = max(anchor, day_start)
            key = cutoff_day.isoformat()
            values = daily.get((key, start.isoformat()), (None, None))
            if None in values:
                if start == day_start:
                    break
                full_day = daily.get((key, day_start.isoformat()), (None, None))
                if None in full_day:
                    break
                opening_day_uncertainty = fsum(full_day) / cfg.kwh_per_l
            else:
                consumed.extend(values)
            cutoff_day += ONE_DAY

        cutoff = midnight(cutoff_day, zone)
        if cutoff_day == first and end != first:
            return None, None, None
        received = fsum(litres for _, at, litres in deliveries if instant(at) <= cutoff)
        upper = cfg.initial_l + received - fsum(consumed) / cfg.kwh_per_l
        return cutoff, upper - opening_day_uncertainty, upper

    def _period(self, daily, first, end, anchor=None):
        zone = self.config.zone
        count = max(0, (end - first).days)
        heating, dhw = [], []
        paired = 0
        for offset in range(count):
            day = first + ONE_DAY * offset
            start = midnight(day, zone)
            if anchor is not None and offset == 0:
                start = anchor
            h, w = daily.get((day.isoformat(), start.isoformat()), (None, None))
            if h is not None:
                heating.append(h)
            if w is not None:
                dhw.append(w)
            paired += h is not None and w is not None
        h = fsum(heating) if len(heating) == count else None
        w = fsum(dhw) if len(dhw) == count else None
        values = {"heating": h, "dhw": w, "total": h + w if h is not None and w is not None else None}
        result = {
            "from": first.isoformat(),
            "until_exclusive": end.isoformat(),
            "expected_intervals": count,
            "complete_intervals": paired,
            "heating_intervals": len(heating),
            "dhw_intervals": len(dhw),
            "partial_first_day": anchor is not None and anchor != midnight(first, zone),
        }
        for usage, kwh in values.items():
            result[f"{usage}_kwh"] = kwh
            result[f"{usage}_l"] = kwh / self.config.kwh_per_l if kwh is not None else None
        return result
