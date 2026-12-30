from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, timedelta
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from smart_tc_fuel_ledger.ledger import Config, Ledger, instant, midnight


ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "smart_tc_fuel_ledger" / "examples"
STAMP = "2026-03-30T06:00:00+02:00"
NOW = instant("2026-03-30T08:00:00+02:00")


def fixture(name):
    return json.loads((EXAMPLES / f"{name}.json").read_text())


class LedgerTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "fuel.sqlite"
        self.cfg = Config(**fixture("site"))
        self.ledger = Ledger(self.path, self.cfg)
        self.batch = fixture("history")

    def ingest(self, observed_at=STAMP):
        self.batch["observed_at"] = observed_at
        self.ledger.import_history(**self.batch, now=NOW)

    def test_usage_units_and_calendar_rollups(self):
        self.ingest()
        report = self.ledger.report(NOW)
        self.assertEqual(report["daily"]["heating_l"], 8)
        self.assertEqual(report["daily"]["dhw_l"], 0)
        self.assertEqual(report["daily"]["total_kwh"], 80)
        self.assertIsNone(report["monthly"]["total_kwh"])
        self.assertIsNone(report["annual"]["total_kwh"])
        self.assertEqual(report["monthly"]["complete_intervals"], 2)
        self.assertEqual(report["estimated_stock_l"], 2480)
        self.assertEqual(report["estimated_days_to_reserve"], 198)
        twice = Ledger(self.path, replace(self.cfg, kwh_per_l=20), read_only=True)
        self.assertEqual(twice.report(NOW)["estimated_stock_l"], 2490)

    def test_full_month_and_year_use_daily_rows_once(self):
        self.cfg = replace(self.cfg, anchor="2026-01-01T00:00:00+01:00")
        self.ledger = Ledger(self.path.with_name("annual.sqlite"), self.cfg)
        days = (date(2026, 3, 30) - date(2026, 1, 1)).days
        self.batch["readings"] = [self.row(date(2026, 1, 1) + timedelta(days=n)) for n in range(days)]
        self.ingest()
        report = self.ledger.report(NOW)
        self.assertEqual(report["monthly"]["total_kwh"], 29 * 25)
        self.assertEqual(report["annual"]["total_kwh"], 88 * 25)

    def row(self, day, *, start=None, heating=20, dhw=5, zero_confirmed=False):
        zone = self.cfg.zone
        return {
            "day": day.isoformat(),
            "start": (start or midnight(day, zone)).isoformat(),
            "end": midnight(day + timedelta(days=1), zone).isoformat(),
            "heating_kwh": heating, "dhw_kwh": dhw, "zero_confirmed": zero_confirmed,
        }

    def test_measured_partial_replaces_midday_inventory_range(self):
        self.cfg = replace(self.cfg, anchor="2026-03-28T15:00:00+01:00")
        self.ledger = Ledger(self.path.with_name("partial.sqlite"), self.cfg)
        self.batch["readings"].append(self.row(date(2026, 3, 27), heating=200))
        self.ingest()
        report = self.ledger.report(NOW)
        self.assertIsNone(report["estimated_stock_l"])
        self.assertEqual(report["stock_state"], "current")
        self.assertEqual(report["stock_basis"], "opening_day_range")
        self.assertEqual(report["quality"], "estimated")
        self.assertEqual((report["estimated_stock_low_l"], report["estimated_stock_high_l"]), (2480, 2492))
        self.assertTrue(report["stock_coverage"]["partial_first_day"])
        self.batch["readings"] = [self.row(date(2026, 3, 28), start=self.cfg.start)]
        self.ingest("2026-03-30T06:30:00+02:00")
        report = self.ledger.report(NOW)
        self.assertEqual(report["estimated_stock_l"], 2489.5)
        self.assertEqual(report["stock_basis"], "covered")
        self.assertEqual(report["monthly"]["complete_intervals"], 3)
        self.assertIsNone(report["estimated_days_to_reserve"])

    def test_later_midday_delivery_is_applied_once_and_pending_is_visible(self):
        self.ingest()
        delivery = fixture("delivery")
        self.ledger.add_delivery(**delivery, now=NOW)
        self.ledger.add_delivery(**delivery, now=NOW)
        with self.assertRaises((ValueError, sqlite3.IntegrityError)):
            self.ledger.add_delivery(**dict(delivery, delivery_id="second-key"), now=NOW)
        with self.assertRaises(ValueError):
            self.ledger.add_delivery(**dict(delivery, litres=900), now=NOW)
        self.ledger.add_delivery(**dict(delivery, delivery_id="pending", at=STAMP), now=NOW)
        report = self.ledger.report(NOW)
        self.assertEqual(report["estimated_stock_l"], 2880)
        self.assertEqual([r["accounted"] for r in report["deliveries"]], [True, False])

    def test_restarts_duplicate_imports_and_late_corrections(self):
        self.ingest()
        self.ledger = Ledger(self.path, self.cfg)
        self.ingest()
        original = json.loads(json.dumps(self.batch))
        self.batch["readings"][0]["heating_kwh"] = 50
        self.ingest("2026-03-30T06:30:00+02:00")
        self.ledger.import_history(**original, now=NOW)
        self.assertEqual(self.ledger.report(NOW)["estimated_stock_l"], 2485)
        self.batch["readings"][0]["heating_kwh"] = 60
        with self.assertRaises(ValueError):
            self.ingest("2026-03-30T06:30:00+02:00")
        self.assertEqual(self.ledger.report(NOW)["estimated_stock_l"], 2485)

    def test_unknown_zero_and_missing_day_are_not_consumption(self):
        self.batch["readings"][1]["zero_confirmed"] = False
        self.ingest()
        report = self.ledger.report(NOW)
        self.assertEqual(report["daily"]["heating_kwh"], 80)
        self.assertIsNone(report["daily"]["total_kwh"])
        self.assertEqual(report["estimated_stock_l"], 2488)
        self.assertEqual(report["stock_as_of"], "2026-03-29T00:00:00+01:00")
        self.assertEqual(report["stock_state"], "stale")
        self.assertIn("data_unavailable", report["alerts"])
        self.batch["readings"] = [self.batch["readings"][0]]
        self.ingest("2026-03-30T07:00:00+02:00")
        self.assertIsNone(self.ledger.report(NOW)["estimated_days_to_reserve"])

    def test_missing_opening_day_has_no_bound_until_late_correction(self):
        self.cfg = replace(self.cfg, anchor="2026-03-28T15:00:00+01:00", initial_l=1010)
        self.ledger = Ledger(self.path.with_name("correction.sqlite"), self.cfg)
        opening = self.batch["readings"].pop(0)
        self.ingest()
        report = self.ledger.report(NOW)
        self.assertIsNone(report["estimated_stock_low_l"])
        self.assertIsNone(report["estimated_stock_high_l"])

        self.batch["readings"] = [opening]
        self.ingest("2026-03-30T06:30:00+02:00")
        report = self.ledger.report(NOW)
        self.assertEqual((report["estimated_stock_low_l"], report["estimated_stock_high_l"]), (990, 1002))
        self.assertIn("order_threshold", report["alerts"])

        opening["heating_kwh"] = 0
        opening["zero_confirmed"] = True
        self.ingest("2026-03-30T07:00:00+02:00")
        report = self.ledger.report(NOW)
        self.assertEqual(report["estimated_stock_low_l"], 1000)
        self.assertEqual(report["estimated_stock_high_l"], 1002)

    def test_outage_across_midnights_keeps_dated_range_and_suspends_forecasts(self):
        self.cfg = replace(self.cfg, anchor="2026-03-28T15:00:00+01:00", initial_l=1020)
        self.ledger = Ledger(self.path.with_name("outage.sqlite"), self.cfg)
        closed_day = self.row(date(2026, 3, 30))
        now = instant("2026-04-04T08:00:00+02:00")
        self.batch["readings"].append(closed_day)
        self.ledger.import_history(**dict(self.batch, observed_at="2026-03-31T06:00:00+02:00"), now=now)
        baseline = self.ledger.report(instant("2026-03-31T08:00:00+02:00"))
        self.assertEqual(baseline["estimated_days_to_order"], 0)
        self.assertEqual(baseline["estimated_days_to_reserve"], 94.76)
        self.ledger.add_delivery(site=self.cfg.site, source=self.cfg.source, delivery_id="after-cutoff",
                                 at="2026-04-01T10:00:00+02:00", litres=400, now=now)
        self.ledger.import_history(site=self.cfg.site, source=self.cfg.source,
                                   observed_at="2026-04-01T06:00:00+02:00", status="unavailable", now=now)
        report = Ledger(self.ledger.path, self.cfg, read_only=True).report(now)
        self.assertEqual(report["estimated_stock_low_l"], baseline["estimated_stock_low_l"])
        self.assertEqual(report["estimated_stock_high_l"], baseline["estimated_stock_high_l"])
        self.assertEqual(report["stock_as_of"], "2026-03-31T00:00:00+02:00")
        self.assertEqual(report["target_stock_as_of"], "2026-04-04T00:00:00+02:00")
        self.assertEqual(report["stock_state"], "stale")
        self.assertEqual(report["alerts"], ["data_unavailable", "order_threshold"])
        self.assertIsNone(report["estimated_days_to_order"])
        self.assertIsNone(report["estimated_days_to_reserve"])
        self.assertFalse(report["deliveries"][0]["accounted"])

        # A fresh response beyond a gap cannot move the accounting cutoff.
        self.batch["readings"] = [self.row(date(2026, 4, 3))]
        self.ledger.import_history(**dict(self.batch, observed_at=now.isoformat()), now=now)
        recovered_source_only = self.ledger.report(now)
        self.assertEqual(recovered_source_only["source_status"], "ok")
        self.assertEqual(recovered_source_only["stock_state"], "stale")
        self.assertEqual(recovered_source_only["stock_as_of"], report["stock_as_of"])

        self.batch["readings"] = [self.row(date(2026, 3, 31)), self.row(date(2026, 4, 1)),
                                  self.row(date(2026, 4, 2))]
        self.ledger.import_history(**dict(self.batch, observed_at=now.isoformat()), now=now)
        recovered = self.ledger.report(now)
        self.assertEqual(recovered["stock_state"], "current")
        self.assertEqual(recovered["stock_as_of"], recovered["target_stock_as_of"])
        self.assertTrue(recovered["deliveries"][0]["accounted"])

    def test_confirmed_zero_does_not_create_infinite_autonomy(self):
        for row in self.batch["readings"]:
            row.update(heating_kwh=0, dhw_kwh=0, zero_confirmed=True)
        self.ingest()
        report = self.ledger.report(NOW)
        self.assertEqual(report["estimated_stock_l"], 2500)
        self.assertIsNone(report["estimated_days_to_reserve"])

    def test_no_cross_site_source_or_calendar_references(self):
        for key, wrong in (("site", "secondary-other"), ("source", "smart-tc-other"),
                           ("day_zone", "UTC"), ("basis", "delivered_kwh")):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    self.ledger.import_history(**dict(self.batch, **{key: wrong}), now=NOW)
        with self.assertRaises(ValueError):
            Ledger(self.path, replace(self.cfg, site="secondary-other"))
        with self.assertRaises(ValueError):
            Ledger(self.path, replace(self.cfg, source="other"))
        with self.assertRaises(ValueError):
            replace(self.cfg, site="principal")
        self.assertIsNone(self.ledger.report(NOW)["estimated_stock_l"])

    def test_duplicate_or_invalid_rows_roll_back_whole_batch(self):
        original = self.batch["readings"][0]
        for extra in (dict(original), dict(original, cooling_kwh=1),
                      dict(original, end="2026-03-31T00:00:00+02:00"),
                      dict(original, heating_kwh=-1)):
            self.batch["readings"] = [original, extra]
            with self.assertRaises(ValueError):
                self.ingest()
            self.assertEqual(self.ledger.report(NOW)["stock_coverage"]["complete_intervals"], 0)

    def test_daylight_saving_23_and_25_hours_and_utc_bucket(self):
        zone = self.cfg.zone
        for day, expected in ((date(2026, 3, 29), 23), (date(2026, 10, 25), 25)):
            self.assertEqual(midnight(day + timedelta(days=1), zone) - midnight(day, zone),
                             timedelta(hours=expected))
        self.ingest()
        self.assertEqual(self.ledger.report(NOW)["daily"]["total_kwh"], 80)
        utc = replace(self.cfg, day_zone="UTC", anchor="2026-03-28T00:00:00+00:00")
        ledger = Ledger(self.path.with_name("utc.sqlite"), utc)
        with self.assertRaises(ValueError):
            ledger.import_history(**dict(self.batch, day_zone="UTC"), now=NOW)
        self.cfg = utc
        readings = [self.row(date(2026, 3, day)) for day in (28, 29)]
        ledger.import_history(**dict(self.batch, day_zone="UTC", readings=readings), now=NOW)
        self.assertEqual(ledger.report(NOW)["stock_as_of"], "2026-03-30T02:00:00+02:00")

    def test_rate_limit_outage_reauth_and_recovery(self):
        self.ingest()
        for event, time in (("rate_limited", "07:00"), ("reauth_required", "07:10"),
                            ("unavailable", "07:20")):
            outage = fixture("unavailable")
            if event != "rate_limited":
                del outage["retry_at"]
            outage.update(status=event, observed_at=f"2026-03-30T{time}:00+02:00")
            self.ledger.import_history(**outage, now=NOW)
            report = self.ledger.report(NOW)
            self.assertEqual(report["source_status"], event)
            self.assertEqual(report["estimated_stock_l"], 2480)
            self.assertIsNone(report["estimated_days_to_reserve"])
            self.assertEqual(report["quality"], "degraded")
            if event == "rate_limited":
                self.assertEqual(report["retry_at"], instant(outage["retry_at"]).isoformat())
            else:
                self.assertIsNone(report["retry_at"])
        self.ingest("2026-03-30T07:40:00+02:00")
        self.assertEqual(self.ledger.report(NOW)["quality"], "ok")

    def test_freshness_publication_delay_and_thresholds(self):
        cfg = replace(self.cfg, max_age_hours=1, initial_l=510)
        self.ledger = Ledger(self.path.with_name("alerts.sqlite"), cfg)
        self.ingest()
        now = instant("2026-03-30T06:30:00+02:00")
        self.assertEqual(self.ledger.report(now)["alerts"], ["critical_stock", "low_autonomy"])
        self.assertIn("data_unavailable", self.ledger.report(NOW)["alerts"])
        earlier = instant("2026-03-30T02:59:00+02:00")
        self.assertEqual(self.ledger.report(earlier)["daily"]["from"], "2026-03-28")

    def test_parallel_reimports_do_not_duplicate_history(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: self.ledger.import_history(**self.batch, now=NOW), range(8)))
        self.assertEqual(self.ledger.report(NOW)["estimated_stock_l"], 2480)

    def test_cli_examples_and_anonymous_diagnostic(self):
        def run(action, *args):
            command = [sys.executable, "-m", "smart_tc_fuel_ledger", "--config",
                       str(EXAMPLES / "site.json"), "--db", str(self.path),
                       "--as-of", NOW.isoformat(), action, *map(str, args)]
            return json.loads(subprocess.check_output(command, cwd=ROOT, text=True))

        diagnostic = run("diagnose", EXAMPLES / "history.json")
        self.assertEqual(diagnostic["paired_intervals"], 2)
        self.assertNotIn("site", diagnostic)
        self.assertNotIn("observed_at", diagnostic)
        self.assertEqual(run("import", EXAMPLES / "history.json"), {"accepted": True})
        self.assertEqual(run("delivery", EXAMPLES / "delivery.json"), {"accepted": True})
        self.assertEqual(run("report")["estimated_stock_l"], 2880)


if __name__ == "__main__":
    unittest.main()
