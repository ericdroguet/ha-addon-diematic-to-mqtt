from datetime import datetime
import unittest
from unittest.mock import patch

import house_control as h
import shadow_schedule as s
from test_house_control import T, iso, snapshot


class ScheduleTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(h.DANFOSS, {
            "climate.lab_a": "select.lab_a", "climate.lab_b": "select.lab_b",
            "climate.lab_c": "select.lab_c"}, clear=True))
        self.rows = snapshot()
        self.room = "climate.lab_a"
        self.row = self.rows[self.room]
        self.attrs = self.row["attributes"]
        self.attrs.update(current_temperature=20., temperature=19., away_setpoint=19.,
                          schedule={d: ["14:00-21:00"] for d in h.DAYS})
        self.profiles = s.emitter_profiles({"schema": 1, "rooms": {
            self.room: {"manual_emitters": 4, "controlled_emitters": 5, "note": "fixture"},
            "climate.lab_b": {"manual_emitters": 0, "controlled_emitters": 6}}})

    def test_inventory_is_not_proof_of_heat(self):
        view = s.outlook(self.rows, T, self.profiles)
        self.assertEqual(view[self.room]["manual_emitters"], 4)
        self.assertEqual(view[self.room]["passive_emission"], "possible")
        self.rows.pop(h.PROOF)
        self.assertEqual(s.outlook(self.rows, T, self.profiles)[self.room]["passive_emission"], "unknown")
        self.assertEqual(view["climate.lab_b"]["manual_emitters"], 0)
        self.assertIsNone(view["climate.lab_c"]["manual_emitters"])
        self.assertIsNone(view[self.room]["lead_s"])
        self.assertEqual(view[self.room]["deficit"], 1.5)
        self.assertFalse(view[self.room]["protect"])
        with self.assertRaises(ValueError):
            s.emitter_profiles({"schema": 1, "rooms": {self.room: {"manual_emitters": -1}}})

    def test_night_rate_extends_protection_only_with_three_windows(self):
        phase = {"windows": 2, "mean_c_per_hour": .75}
        rates = {self.room: {"phases": {"heating": phase}}}
        self.assertFalse(s.outlook(self.rows, T, self.profiles, night_rates=rates)[self.room]["protect"])
        phase["windows"] = 3
        info = s.outlook(self.rows, T, self.profiles, night_rates=rates)[self.room]
        self.assertEqual(info["lead_s"], 7200)
        self.assertTrue(info["protect"])

    def test_midnight_and_weekend(self):
        schedule = {d: [] for d in h.DAYS}
        schedule["saturday"] = ["00:00-08:00", "17:00-24:00"]
        now = datetime(2026, 12, 18, 23, 45, tzinfo=h.PARIS).timestamp()
        self.assertEqual(s.next_comfort(schedule, now), now+900)
        self.assertEqual(s.next_comfort(schedule, now+9*3600), now+17*3600+900)

    def test_dst_skips_nonexistent_start(self):
        schedule = {d: ["02:30-03:15", "08:00-10:00"] for d in h.DAYS}
        now = datetime(2026, 3, 29, 1, 0, tzinfo=h.PARIS).timestamp()
        self.assertEqual(s.next_comfort(schedule, now), now+6*3600)

    def test_manual_override_and_old_report_do_not_trigger_preheating(self):
        self.attrs["temperature"] = 20.
        self.assertNotIn(self.room, s.outlook(self.rows, T, self.profiles))
        self.attrs["temperature"] = 19.
        self.rows[h.DANFOSS[self.room]]["state"] = "manual"
        self.assertNotIn(self.room, s.outlook(self.rows, T, self.profiles))
        self.rows[h.DANFOSS[self.room]]["state"] = "schedule"
        self.row["last_reported"] = iso(T-1800)
        self.assertNotIn(self.room, s.outlook(self.rows, T, self.profiles))
