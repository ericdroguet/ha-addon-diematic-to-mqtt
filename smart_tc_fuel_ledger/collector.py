"""Read-only daily history adapter for a separately authorized Remeha session."""

import asyncio
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
import re
from uuid import UUID

from .ledger import ONE_DAY, instant, midnight, number


USAGES = {"heating": "heatingEnergyConsumed", "dhw": "hotWaterEnergyConsumed"}
ABS_TOLERANCE_KWH = 0.05


@dataclass(frozen=True)
class ReadResponse:
    status: int | None
    payload: object = field(default=None, repr=False)
    retry_after: str | None = None


async def read_with_session(request, path, *, params):
    """Use the existing client's request callable without reading its credentials."""
    if path != "/homes/dashboard" and not re.fullmatch(
        r"/appliances/[0-9a-f-]{36}/energyconsumption/daily", path
    ):
        raise ValueError("This transport only reads dashboard and daily history")
    async with await request("GET", path, params=params, allow_redirects=False) as response:
        payload = await response.json() if response.status == 200 else None
        return ReadResponse(response.status, payload, response.headers.get("Retry-After"))


@dataclass(frozen=True)
class SourceConfirmation:
    single_oil_generator: bool = False
    input_energy_kwh: bool = False
    boundaries_verified: bool = False

    @property
    def confirmed(self):
        return all(value is True for value in (self.single_oil_generator, self.input_energy_kwh,
                                               self.boundaries_verified))


@dataclass(frozen=True)
class Observation:
    binding: object = field(repr=False)
    first: date
    until: date
    observed: datetime
    status: str
    daily: dict = field(repr=False)
    retry_at: datetime | None = None


def retry_after(value, observed):
    if not value:
        return None
    try:
        retry = (observed + timedelta(seconds=int(value)) if value.isascii() and value.isdigit()
                 else parsedate_to_datetime(value))
        if retry.utcoffset() is not None and retry > observed:
            return retry
    except (ValueError, TypeError, OverflowError):
        pass
    return None


class DailyCollector:
    def __init__(self, config, appliance_id, transport, clock):
        self.config = config
        self.appliance_id = str(UUID(appliance_id))
        self.transport = transport
        self.clock = clock
        self._binding = object()
        self.retry_at = None
        self.reauth_required = False
        self.lock = asyncio.Lock()

    async def probe(self, first, until):
        """Read a small explicit window of closed source days, once per call."""
        async with self.lock:
            return await self._probe(first, until)

    async def _probe(self, first, until):
        now = self.clock()
        zone = self.config.zone
        closed_until = (now - timedelta(hours=self.config.publication_delay_hours)).astimezone(zone).date()
        if not 1 <= (until - first).days <= 31 or until > closed_until:
            raise ValueError("Select 1–31 closed days in the declared source calendar")
        if self.reauth_required:
            return self._observation(first, until, "reauth_required")
        if self.retry_at and now < self.retry_at:
            return Observation(self._binding, first, until, now, "rate_limited", {}, self.retry_at)

        try:
            async with asyncio.timeout(30):
                dashboard = await self.transport("/homes/dashboard", params={"t": int(now.timestamp())})
                if dashboard.status != 200:
                    return self._failure(first, until, dashboard)
                appliances = dashboard.payload["appliances"]
                matches = [item for item in appliances if item.get("applianceId") == self.appliance_id]
                if len(matches) != 1:
                    return self._observation(first, until, "unverified")
                # The public client uses an inclusive endDate at one-second resolution.
                params = {
                    "startDate": midnight(first, zone).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "endDate": (midnight(until, zone) - timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
                response = await self.transport(
                    f"/appliances/{self.appliance_id}/energyconsumption/daily", params=params
                )
                if response.status != 200:
                    return self._failure(first, until, response)
                daily = self._normalize(response.payload, first, until)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            return self._observation(first, until, "unverified")
        except Exception as error:
            # OAuth and HTTP exceptions can contain private URLs, headers or IDs.
            status = getattr(error, "status", None)
            headers = getattr(error, "headers", None)
            return self._failure(first, until, ReadResponse(status, retry_after=(
                headers.get("Retry-After") if headers is not None else None
            )))

        return self._observation(first, until, "ok" if daily else "unverified", daily=daily)

    def _observation(self, first, until, status, *, daily=None, retry_at=None):
        return Observation(self._binding, first, until, self.clock(), status, daily or {}, retry_at)

    def _failure(self, first, until, response):
        observed = self.clock()
        if response.status == 401:
            self.reauth_required = True
            return self._observation(first, until, "reauth_required")
        if response.status == 429:
            self.retry_at = retry_after(response.retry_after, observed)
            return Observation(self._binding, first, until, observed, "rate_limited", {}, self.retry_at)
        return self._observation(first, until, "unavailable")

    def _normalize(self, payload, first, until):
        zone = self.config.zone
        rows = {}
        for record in payload["data"]:
            stamp = instant(record["timeStamp"])
            day = stamp.astimezone(zone).date()
            if stamp != midnight(day, zone) or not first <= day < until or day in rows:
                raise ValueError("Unexpected history bucket")
            values = {}
            for usage, field in USAGES.items():
                value = record.get(field)
                values[usage] = number(value) if value is not None else None
            rows[day] = values
        return rows

    def ledger_batch(self, observation, confirmation, *, verified_zeros=()):
        """Only export fuel-input readings after the owner has confirmed the source."""
        self._check_binding(observation)
        config = self.config
        batch = {"site": config.site, "source": config.source,
                 "observed_at": observation.observed.isoformat(), "status": observation.status}
        if observation.retry_at is not None:
            batch["retry_at"] = observation.retry_at.isoformat()
        if observation.status != "ok":
            return batch
        if not confirmation.confirmed:
            batch["status"] = "unverified"
            return batch
        rows = []
        for day, by_usage in sorted(observation.daily.items()):
            row = {
                "day": day.isoformat(),
                "start": midnight(day, config.zone).isoformat(),
                "end": midnight(day + ONE_DAY, config.zone).isoformat(),
                "zero_confirmed": True,
            }
            for usage, value in by_usage.items():
                row[f"{usage}_kwh"] = None if value == 0 and (day, usage) not in verified_zeros else value
            rows.append(row)
        return dict(batch, basis="oil_input_kwh", day_zone=config.day_zone, readings=rows)

    def _check_binding(self, observation):
        if observation.binding is not self._binding:
            raise ValueError("Observation belongs to another collector")

    def compare_app(self, observations, app_rows, *, app_day_zone):
        """Compare app observations in memory and return counts only."""
        requested = set()
        daily = {}
        statuses = Counter()
        for observation in sorted(observations, key=lambda item: item.observed):
            self._check_binding(observation)
            statuses[observation.status] += 1
            requested.update(range(observation.first.toordinal(), observation.until.toordinal()))
            for day, values in observation.daily.items():
                previous = daily.get(day)
                if previous and previous[0] == observation.observed and previous[1] != values:
                    raise ValueError("Conflicting probe rows at the same time")
                daily[day] = (observation.observed, values)

        summary = {
            "observation_statuses": dict(statuses),
            "day_zone": self.config.day_zone,
            "requested_days": len(requested),
            "received_days": len(daily),
            "comparisons": {},
        }
        if app_day_zone != self.config.day_zone:
            summary["comparison_status"] = "calendar_mismatch"
            return summary
        summary["comparison_status"] = "compared"
        for row in app_rows:
            if set(row) != {"period", "from", "until", "heating_kwh", "dhw_kwh"}:
                raise ValueError("Unexpected app comparison fields")
            period = row["period"]
            first, until = date.fromisoformat(row["from"]), date.fromisoformat(row["until"])
            maximum_days = {"daily": 1, "monthly": 31, "annual": 366}.get(period, 0)
            if not 1 <= (until - first).days <= maximum_days:
                raise ValueError("Invalid app comparison period")
            bucket = summary["comparisons"].setdefault(period, {})
            for usage in USAGES:
                counts = bucket.setdefault(usage, Counter())
                expected = row[f"{usage}_kwh"]
                if expected is not None:
                    expected = number(expected)
                values = [daily.get(date.fromordinal(day), (None, {}))[1].get(usage)
                          for day in range(first.toordinal(), until.toordinal())]
                if None in values or expected is None:
                    counts["incomplete"] += 1
                else:
                    counts["match" if abs(sum(values) - expected) <= ABS_TOLERANCE_KWH else "diff"] += 1
        return summary
