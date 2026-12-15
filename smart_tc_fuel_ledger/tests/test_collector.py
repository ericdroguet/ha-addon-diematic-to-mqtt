from dataclasses import replace
from datetime import date, timedelta
from functools import partial
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock

from smart_tc_fuel_ledger.__main__ import replay_probe
from smart_tc_fuel_ledger.collector import DailyCollector, ReadResponse, SourceConfirmation, read_with_session
from smart_tc_fuel_ledger.ledger import Config, Ledger
from test_ledger import NOW, fixture


FIRST = date(2026, 3, 28)
UNTIL = date(2026, 3, 30)
CONFIRMED = SourceConfirmation(True, True, True)


class CollectorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.fixture = fixture("probe")
        self.config = Config(**fixture("site"))
        self.device = self.fixture["appliance_id"]
        window = self.fixture["windows"][0]
        self.dashboard = ReadResponse(**window["dashboard"])
        self.history = ReadResponse(**window["history"])
        self.transport = AsyncMock(side_effect=[self.dashboard, self.history])
        self.now = NOW
        self.collector = DailyCollector(self.config, self.device, self.transport, lambda: self.now)

    async def test_exact_route_bounds_and_confirmation_before_import(self):
        observation = await self.collector.probe(FIRST, UNTIL)
        self.assertEqual(observation.status, "ok")
        self.assertEqual(self.transport.await_args_list[0].args, ("/homes/dashboard",))
        self.assertEqual(self.transport.await_args_list[1].args,
                         (f"/appliances/{self.device}/energyconsumption/daily",))
        self.assertEqual(self.transport.await_args_list[1].kwargs["params"], {
            "startDate": "2026-03-27T23:00:00Z", "endDate": "2026-03-29T21:59:59Z",
        })
        blocked = self.collector.ledger_batch(observation, SourceConfirmation(True, True))
        self.assertEqual(blocked["status"], "unverified")
        self.assertNotIn("readings", blocked)
        batch = self.collector.ledger_batch(observation, CONFIRMED)
        self.assertIsNone(batch["readings"][1]["dhw_kwh"])
        batch = self.collector.ledger_batch(observation, CONFIRMED,
                                           verified_zeros={(date(2026, 3, 29), "dhw")})
        self.assertEqual(batch["readings"][1]["dhw_kwh"], 0)
        self.assertNotIn(self.device, str(batch))
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp) / "fuel.sqlite", self.config)
            ledger.import_history(**batch, now=self.now)
            self.assertEqual(ledger.report(self.now)["estimated_stock_l"], 2480)

    async def test_blocks_wrong_appliance_and_open_or_unbounded_windows(self):
        self.transport.side_effect = [ReadResponse(200, {"appliances": []})]
        self.assertEqual((await self.collector.probe(FIRST, UNTIL)).status, "unverified")
        self.assertEqual(self.transport.await_count, 1)
        for first, until in ((FIRST, UNTIL + timedelta(days=1)),
                             (FIRST - timedelta(days=60), UNTIL), (UNTIL, FIRST)):
            with self.assertRaises(ValueError):
                await self.collector.probe(first, until)
        self.assertEqual(self.transport.await_count, 1)

    async def test_duplicate_out_of_range_and_wrong_clock_reject_complete_response(self):
        rows = self.history.payload["data"]
        for bad in ([rows[0], rows[0]],
                    [dict(rows[0], timeStamp="2026-03-27T22:00:00Z")],
                    [dict(rows[0], timeStamp="2026-03-29T22:00:00Z")],
                    [dict(rows[0], heatingEnergyConsumed=-10)]):
            self.transport.side_effect = [self.dashboard, ReadResponse(200, {"data": bad})]
            observation = await self.collector.probe(FIRST, UNTIL)
            self.assertEqual(observation.status, "unverified")
            self.assertFalse(observation.daily)

    async def test_ignores_delivered_fields_and_marks_missing_data(self):
        payload = {"data": [{"timeStamp": "2026-03-27T23:00:00Z", "heatingEnergyDelivered": 50}]}
        self.transport.side_effect = [self.dashboard, ReadResponse(200, payload)]
        result = await self.collector.probe(FIRST, UNTIL)
        readings = self.collector.ledger_batch(result, CONFIRMED)["readings"]
        self.assertEqual(len(readings), 1)
        self.assertIsNone(readings[0]["heating_kwh"])
        summary = self.collector.compare_app([result], self.fixture["app_rows"], app_day_zone="Europe/Paris")
        self.assertEqual(summary["comparisons"]["daily"]["heating"], {"incomplete": 2})

    async def test_rate_limit_blocks_reads_until_retry_after(self):
        self.transport.side_effect = [self.dashboard, ReadResponse(429, retry_after="120"),
                                      self.dashboard, self.history]
        result = await self.collector.probe(FIRST, UNTIL)
        self.assertEqual(result.status, "rate_limited")
        self.assertEqual(result.retry_at, self.now + timedelta(seconds=120))
        suppressed = await self.collector.probe(FIRST, UNTIL)
        self.assertEqual(suppressed.status, "rate_limited")
        self.assertEqual(self.transport.await_count, 2)
        self.now += timedelta(minutes=2)
        self.assertEqual((await self.collector.probe(FIRST, UNTIL)).status, "ok")
        self.assertEqual(self.transport.await_count, 4)

    async def test_reauthentication_latches_and_transport_failures_are_redacted(self):
        self.transport.side_effect = [ReadResponse(401)]
        self.assertEqual((await self.collector.probe(FIRST, UNTIL)).status, "reauth_required")
        self.assertEqual((await self.collector.probe(FIRST, UNTIL)).status, "reauth_required")
        self.assertEqual(self.transport.await_count, 1)
        self.transport.side_effect = OSError("private payload from mock")
        restarted = DailyCollector(self.config, self.device, self.transport, lambda: self.now)
        result = await restarted.probe(FIRST, UNTIL)
        self.assertEqual(result.status, "unavailable")
        self.assertNotIn("private payload", repr(result))

    async def test_diagnostics_anonymize_matches_and_report_calendar_mismatch(self):
        summary = await replay_probe(self.config, self.fixture, self.now)
        self.assertEqual(summary["comparisons"]["daily"]["heating"], {"match": 2})
        self.assertEqual(summary["comparisons"]["monthly"]["dhw"], {"incomplete": 1})
        self.assertEqual(summary["comparisons"]["annual"]["dhw"], {"incomplete": 1})
        self.assertNotIn(self.device, repr(summary))
        self.assertNotIn(FIRST.isoformat(), repr(summary))
        self.fixture["app_day_zone"] = "UTC"
        mismatch = await replay_probe(self.config, self.fixture, self.now)
        self.assertEqual(mismatch["comparison_status"], "calendar_mismatch")
        self.assertFalse(mismatch["comparisons"])

    async def test_joins_reviewed_windows_as_aggregate_and_checks_each_usage(self):
        rows = self.history.payload["data"]
        self.transport.side_effect = [self.dashboard, ReadResponse(200, {"data": rows[:1]}),
                                      self.dashboard, ReadResponse(200, {"data": rows[1:]})]
        next_day = FIRST + timedelta(days=1)
        windows = [await self.collector.probe(FIRST, next_day),
                   await self.collector.probe(next_day, UNTIL)]
        app = [{"period": "monthly", "from": FIRST.isoformat(), "until": UNTIL.isoformat(),
                "heating_kwh": 180, "dhw_kwh": 21}]
        report = self.collector.compare_app(windows, app, app_day_zone="Europe/Paris")
        self.assertEqual(report["comparisons"]["monthly"], {"heating": {"match": 1}, "dhw": {"diff": 1}})
        foreign = DailyCollector(replace(self.config, site="secondary-other"), self.device,
                                 self.transport, lambda: self.now)
        with self.assertRaises(ValueError):
            foreign.ledger_batch(windows[0], CONFIRMED)
        with self.assertRaises(ValueError):
            foreign.compare_app(windows, app, app_day_zone="Europe/Paris")

    async def test_uses_get_only_with_bound_session_and_no_redirects(self):
        class FakeResponse:
            status = 200
            headers = {}

            def __init__(self, content):
                self.content = content

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                pass

            async def json(self):
                return self.content

        request = AsyncMock(side_effect=[FakeResponse(self.dashboard.payload),
                                         FakeResponse(self.history.payload)])
        transport = partial(read_with_session, request)
        client = DailyCollector(self.config, self.device, transport, lambda: self.now)
        self.assertEqual((await client.probe(FIRST, UNTIL)).status, "ok")
        self.assertEqual(request.await_count, 2)
        for call in request.await_args_list:
            self.assertEqual(call.args[0], "GET")
            self.assertFalse(call.kwargs["allow_redirects"])
        with self.assertRaises(ValueError):
            await transport("/unapproved-route", params={})
        self.assertEqual(request.await_count, 2)
