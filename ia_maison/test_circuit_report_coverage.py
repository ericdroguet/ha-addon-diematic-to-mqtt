import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import circuit_report_coverage as c


START = datetime(2041, 1, 1, tzinfo=timezone.utc).timestamp()


def iso(second):
    return datetime.fromtimestamp(START + second, timezone.utc).isoformat()


def row(second, is_head, value=19):
    return {
        "state": "auto" if is_head else str(value),
        "attributes": ({"current_temperature": value} if is_head else
                       {"unit_of_measurement": "°C", "device_class": "temperature"}),
        "last_reported": iso(second), "last_updated": iso(0),
    }


class TestReportCoverage(unittest.TestCase):
    def setUp(self):
        self.coverage = c.ReportCoverage()

    def tick(self, now, head, ambient):
        self.coverage.observe(START + now, row(head, True), row(ambient, False))
        return self.coverage.status()

    def test_two_clocks_qualify_independently_even_at_constant_temperature(self):
        self.tick(0, 0, 0)
        first = self.tick(360, 359, 360)
        self.assertEqual(first["polls"]["ambient_qualified"], 1)
        self.assertEqual(first["polls"]["both_qualified"], 0)
        self.assertEqual(first["sources"]["head"]["last_result"], "reports_too_close")
        end = self.tick(361, 360, 360)
        self.assertEqual(end["polls"], {"total": 3, "both_qualified": 1,
                                        "both_qualified_fraction": 1 / 3, "ambient_qualified": 2})
        self.assertEqual(end["sources"]["ambient"]["distinct_reports"], 2)
        self.assertEqual(end["sources"]["ambient"]["duplicate_reads"], 1)
        self.assertEqual(end["sources"]["head"]["last_span_seconds"], 360)
        self.assertEqual(end["elapsed_observation_seconds"], 361)

    def test_rolling_window_bounds_are_inclusive(self):
        self.tick(0, 0, 0)
        self.assertEqual(self.tick(900, 900, 900)["polls"]["both_qualified"], 1)
        later = self.tick(900.01, 900, 900)
        for source in later["sources"].values():
            self.assertEqual(source["last_result"], "only_one_report")
        stale = self.tick(1800.01, 900, 900)
        self.assertEqual(stale["sources"]["ambient"]["last_result"], "stale_report")

    def test_changing_updated_without_report_never_creates_a_report(self):
        for name, is_head in (("ambient", False), ("head", True)):
            with self.subTest(name=name):
                self.coverage = c.ReportCoverage()
                for now in (0, 360, 600):
                    modified = row(now, is_head)
                    del modified["last_reported"]
                    modified["last_updated"] = iso(now)
                    self.coverage.observe(START + now, modified if is_head else row(now, True),
                                          row(now, False) if is_head else modified)
                summary = self.coverage.status()
                self.assertEqual(summary["sources"][name]["distinct_reports"], 0)
                self.assertEqual(summary["polls"]["both_qualified"], 0)
                self.assertEqual(summary["sources"][name]["unqualified_polls_by_reason"],
                                 {"missing_or_invalid_last_reported": 3})

    def test_invalid_rows_break_evidence_on_either_source(self):
        changes = [
            ({"attributes": {"restored": True}}, "restored"),
            ({"last_reported": "2041-01-01T00:07:00"}, "missing_or_invalid_last_reported"),
            ({"last_reported": iso(401)}, "future_report"),
            ({"last_reported": iso(350)}, "regressed_report"),
            ({"last_updated": iso(401)}, "invalid_last_updated"),
            ({"state": "unavailable"}, "unavailable"),
        ]
        for name, is_head in (("head", True), ("ambient", False)):
            for update, reason in changes:
                with self.subTest(name=name, reason=reason):
                    self.coverage = c.ReportCoverage()
                    self.tick(0, 0, 0)
                    self.tick(360, 360, 360)
                    bad = dict(row(400, is_head), **update)
                    self.coverage.observe(START + 400, bad if is_head else row(400, True),
                                          row(400, False) if is_head else bad)
                    self.assertEqual(self.coverage.status()["sources"][name]["last_result"], reason)
                    duplicate = self.tick(410, 400, 400)
                    self.assertEqual(duplicate["sources"][name]["last_result"], "awaiting_post_fault_report")
                    self.assertEqual(self.tick(420, 420, 420)["sources"][name]["last_result"], "only_one_report")
                    self.assertEqual(self.tick(780, 780, 780)["sources"][name]["last_result"], "qualified")

    def test_equal_clocks_with_changed_temperature_do_not_create_an_acquisition(self):
        self.tick(0, 0, 0)
        self.coverage.observe(START + 360, row(0, True, 20), row(0, False, 20))
        summary = self.coverage.status()
        for source in summary["sources"].values():
            self.assertEqual(source["distinct_reports"], 1)
            self.assertEqual(source["last_result"], "conflicting_duplicate")

    def test_duplicate_and_regressed_poll_clocks_cannot_add_evidence(self):
        self.tick(0, 0, 0)
        self.tick(400, 400, 400)
        repeat = self.tick(400, 400, 400)
        self.assertEqual(repeat["last_input"], "duplicate_poll")
        rollback = self.tick(390, 390, 390)
        self.assertEqual(rollback["last_input"], "regressed_poll")
        self.assertEqual(rollback["polls"], repeat["polls"])
        recovered = self.tick(500, 400, 400)
        self.assertEqual(recovered["sources"]["ambient"]["last_result"], "awaiting_post_fault_report")
        self.assertEqual(recovered["polls"]["both_qualified"], 1)

    def test_elapsed_and_size_retention_and_restart(self):
        with patch.object(c, "MAX_POLLS", 3), patch.object(c, "MAX_SOURCE_TIMES", 2):
            self.coverage = c.ReportCoverage()
            empty = self.coverage.status()
            self.assertIsNone(empty["polls"]["both_qualified_fraction"])
            for now in (0, 1, 2, 3):
                self.tick(now, now, now)
            capped = self.coverage.status()
            self.assertEqual(capped["polls"]["total"], 3)
            self.assertEqual(capped["sources"]["head"]["last_result"], "sample_capacity")
            self.assertEqual(capped["sources"]["head"]["distinct_reports"], 3)
            old = self.tick(c.RETENTION + 3, 3, 3)
            self.assertEqual(old["polls"]["total"], 1)
            self.assertEqual(old["elapsed_observation_seconds"], 0)
            self.assertEqual(old["sources"]["ambient"]["distinct_reports"], 0)
            self.assertEqual(c.ReportCoverage().status(), empty)

    def test_output_contains_no_raw_state_timestamp_or_entity_id(self):
        raw = row(0, False, 21.875)
        raw["entity_id"] = "sensor.test_bench"
        self.coverage.observe(START, row(0, True), raw)
        exported = json.dumps(self.coverage.status(), allow_nan=False)
        for text in (iso(0), str(int(START)), "21.875", "sensor.test_bench"):
            self.assertNotIn(text, exported)

    def paired(self, now, head_at, head_temp, ambient_at, ambient_temp, action=None):
        head = row(head_at, True, head_temp)
        if action:
            head["attributes"]["hvac_action"] = action
        self.coverage.observe(START + now, head, row(ambient_at, False, ambient_temp))
        return self.coverage.status()["temperature_comparison"]

    def test_pairs_use_each_report_once_and_accept_the_120_second_boundary(self):
        self.paired(0, 0, 20, 0, 19, "heating")
        for now in (50, 100, 150):
            summary = self.paired(now, now, 22, 0, 19, "idle")
            self.assertEqual(summary["pairs"], 1)
        summary = self.paired(270, 150, 22, 270, 20, "heating")
        self.assertEqual(summary["pairs"], 2)
        # Use the demand attached to the newly published head temperature,
        # even if a later read of the same timestamp claims another regime.
        self.assertEqual(summary["by_head_action"]["idle"]["median_signed_c"], 2)
        self.assertEqual(summary["by_head_action"]["heating"]["median_absolute_c"], 1)
        self.assertEqual(self.paired(391.1, 391.1, 18, 270, 20)["pairs"], 2)
        self.assertEqual(self.paired(392.2, 391.1, 18, 271, 19)["pairs"], 2)
        summary = self.paired(393, 391.1, 18, 272, 21)
        self.assertEqual(summary["pairs"], 3)
        self.assertEqual(summary["median_signed_c"], 1)
        self.assertEqual(summary["median_absolute_c"], 2)
        self.assertEqual(summary["by_head_action"]["unknown"]["median_signed_c"], -3)

    def test_faults_and_contradictory_duplicates_do_not_supply_paired_values(self):
        self.paired(0, 0, 22, 0, 20, "idle")
        self.paired(60, 60, 22, 60, 21, "heating")
        # Withdraw this pair if a later HA read contradicts its source timestamp.
        summary = self.paired(70, 60, 19, 60, 21)
        self.assertEqual(summary["pairs"], 1)
        self.assertEqual(summary["by_head_action"]["heating"]["pairs"], 0)
        self.assertIsNone(summary["by_head_action"]["heating"]["median_absolute_c"])
        invalid = dict(row(80, False), attributes={"restored": True})
        self.coverage.observe(START + 80, row(80, True), invalid)
        self.assertEqual(self.paired(81, 80, 19, 80, 19)["pairs"], 1)
        self.assertEqual(self.paired(100, 100, 18, 100, 20)["pairs"], 2)
        self.assertEqual(self.paired(100, 100, 18, 100, 20)["pairs"], 2)

    def test_pair_counts_have_age_and_capacity_limits_and_reset_on_restart(self):
        with patch.object(c, "MAX_POLLS", 2):
            self.coverage = c.ReportCoverage()
            self.paired(0, 0, 23, 0, 19)
            self.paired(100, 100, 22, 100, 20)
            summary = self.paired(200, 200, 21, 200, 20)
            self.assertEqual((summary["pairs"], summary["median_signed_c"]), (2, 1.5))
            summary = self.paired(c.RETENTION + 200, 200, 21, 200, 20)
            self.assertEqual(summary["pairs"], 0)
            self.assertIsNone(summary["median_signed_c"])
            self.assertEqual(summary, c.ReportCoverage().status()["temperature_comparison"])

    def test_non_celsius_or_untyped_values_do_not_enter_deviation_medians(self):
        for is_head, attributes in ((True, {"current_temperature": 21., "temperature_unit": "°F"}),
                                    (False, {"device_class": "temperature"}),
                                    (False, {"unit_of_measurement": "°F", "device_class": "temperature"}),
                                    (False, {"unit_of_measurement": "°C", "device_class": "humidity"})):
            with self.subTest(attributes=attributes):
                self.coverage = c.ReportCoverage()
                head, ambient = row(0, True, 21), row(0, False, 21)
                (head if is_head else ambient)["attributes"] = attributes
                self.coverage.observe(START, head, ambient)
                self.assertEqual(self.coverage.status()["temperature_comparison"]["pairs"], 0)
                self.assertEqual(self.paired(60, 0, 21, 0, 21)["pairs"], 0)
                self.assertEqual(self.paired(120, 120, 21, 120, 21)["pairs"], 1)
