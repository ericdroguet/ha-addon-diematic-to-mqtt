from datetime import datetime
import sqlite3
import unittest
from unittest.mock import patch

import house_control as h
from shadow_morning import estimate
from shadow_morning_log import MorningLog
from test_house_control import iso, snapshot
import weather_forecast as wx


EID = "climate.lab"
MODE = "select.lab"
SLOT = datetime(2026, 1, 5, 6, tzinfo=h.PARIS).timestamp()


class MorningLogTest(unittest.TestCase):
    def setUp(self):
        zones = patch.dict(h.DANFOSS, {EID: MODE}, clear=True)
        zones.start()
        self.addCleanup(zones.stop)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.log = MorningLog(self.db)

    def poll(self, at, temperature=21., *, report=None, clean=None, change=None):
        rows = snapshot(at)
        if report is None:
            report = at
        attrs = rows[EID]["attributes"]
        reduced = datetime.fromtimestamp(report, h.PARIS).hour < 6
        attrs.update(current_temperature=temperature, temperature=19. if reduced else 21.5,
                     away_setpoint=19., hvac_action="idle" if reduced or temperature >= 21.5 else "heating")
        rows[EID].update(last_reported=iso(report), last_updated=iso(report))
        if change:
            change(rows)
        return self.log.observe(rows, clean or {}, at)[EID]

    def start(self, at=SLOT):
        self.poll(at-60)
        return self.poll(at)

    def test_only_real_transition_and_first_crossing_are_recorded(self):
        self.assertFalse(self.poll(SLOT-60))
        self.assertFalse(self.poll(SLOT, report=SLOT-60))
        self.assertFalse(self.poll(SLOT+60, report=SLOT+35))
        self.assertFalse(self.poll(SLOT+120, report=SLOT+35))
        self.assertFalse(self.poll(SLOT+180, 21.4))
        result = self.poll(SLOT+240, 21.5, report=SLOT+209)
        self.assertEqual(result, [dict(scheduled=SLOT, start=SLOT+35, end=SLOT+209,
                                       initial=21., target=21.5, reduced=19.)])
        self.assertEqual(self.poll(SLOT+300, 21.8), result)
        self.log = MorningLog(self.db)
        self.assertFalse(self.poll(SLOT+220, 21.5))  # Not yet known at that instant.
        self.assertEqual(self.poll(SLOT+360), result)
        self.assertFalse(self.poll(SLOT+31*86400))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM observed_mornings").fetchone()[0], 0)

    def test_permanent_day_is_valid_but_mode_changes_interrupt(self):
        def permanent(rows):
            rows["select.zone_c_mode"].update(state="PERM JOUR")
        self.start()
        self.assertFalse(self.poll(SLOT+60, 21.6, change=permanent))
        for at in (SLOT+86400-60, SLOT+86400):
            self.poll(at, change=permanent)
        self.assertEqual(len(self.poll(SLOT+86400+60, 21.6, change=permanent)), 1)

    def test_gap_restart_or_intervention_loses_unfinished_sample(self):
        self.start()
        self.assertFalse(self.poll(SLOT+181, 21.6))
        self.start()
        self.log = MorningLog(self.db)
        self.assertFalse(self.poll(SLOT+60, 21.5))
        self.start()
        self.log.interrupt()
        self.assertFalse(self.poll(SLOT+60, 21.5))
        self.log = MorningLog(self.db)
        self.poll(SLOT+60, report=SLOT-60)
        self.poll(SLOT+120)
        self.assertFalse(self.poll(SLOT+180, 21.6))

    def test_do_not_mix_invalid_or_overridden_readings(self):
        for change in (
                lambda r: r[MODE].update(state="manual"),
                lambda r: r[EID]["context"].update(user_id="operator"),
                lambda r: r[MODE]["context"].update(parent_id="automation"),
                lambda r: r[h.HOUSE_STATE].update(state="away"),
                lambda r: r[EID]["attributes"].update(temperature=22.),
                lambda r: r[EID]["attributes"].update(away_setpoint=17.),
                lambda r: r[EID]["attributes"]["schedule"].update({h.DAYS[3]: []}),
                lambda r: r[EID].update(last_reported=iso(SLOT-1000), last_updated=iso(SLOT-1000)),
                lambda r: r[EID].update(last_reported=iso(SLOT+61)),
                lambda r: r[EID].pop("last_reported"),
                lambda r: r[EID]["attributes"].update(restored=True),
                lambda r: r[h.PROOF]["attributes"].update(hot_water_pump="on"),
                lambda r: r[h.PROOF]["attributes"].update(zone_c_owners={"day":"trial"}),
                lambda r: r[h.DAY].update(state="22.5"),
                lambda r: r["select.zone_c_mode"].update(state="MANUAL"),
                lambda r: r.pop(h.PROOF)):
            with self.subTest(line=change.__code__.co_firstlineno):
                self.start()
                self.assertFalse(self.poll(SLOT+60, change=change))
                self.assertFalse(self.poll(SLOT+120, 21.5))

    def test_no_start_from_handover_alone_or_already_warm_or_no_demand(self):
        self.poll(SLOT)
        self.assertFalse(self.poll(SLOT+60, 21.6))
        self.poll(SLOT-60)
        self.poll(SLOT, 21.5)
        self.assertFalse(self.poll(SLOT+60, 21.6))
        self.poll(SLOT-60)
        self.poll(SLOT, change=lambda r: r[EID]["attributes"].update(hvac_action="idle"))
        self.assertFalse(self.poll(SLOT+60, 21.6))

    def test_conflicting_duplicate_or_old_update_cannot_certify_crossing(self):
        self.start()
        self.assertFalse(self.poll(SLOT+60, 21.6, report=SLOT))
        self.assertFalse(self.poll(SLOT+120, 21.6))
        self.start()
        self.assertFalse(self.poll(SLOT+60, 21.6, change=lambda r: r[EID].update(last_updated=iso(SLOT))))
        self.assertFalse(self.poll(SLOT+120, 21.6))

    def test_change_clock_dates_crossing_even_if_reported_again(self):
        self.start()
        samples = self.poll(SLOT+120, 21.6, change=lambda r: r[EID].update(last_updated=iso(SLOT+87)))
        self.assertEqual(samples[0]["end"], SLOT+87)

    def test_only_forecast_available_at_least_three_hours_early(self):
        def forecast(at, temp):
            return {wx.ENTITY:dict(q="ok", a=dict(retrieved_at=at,
                    hourly={str(int(SLOT)):dict(temp=temp, ghi=0)}))}
        for at in range(int(SLOT)-10800, int(SLOT), 60):
            self.poll(at, clean=forecast(at, 4 if at == SLOT-10800 else 12))
        self.poll(SLOT, clean=forecast(SLOT, 13))
        sample = self.poll(SLOT+60, 21.5)[0]
        self.assertEqual(sample["weather"], dict(outside=4., issued=SLOT-10800, ghi=0, deadline=SLOT))
        tomorrow = SLOT+86400
        self.start(tomorrow)
        self.assertNotIn("weather", self.poll(tomorrow+60, 21.5)[-1])

    def test_one_vote_per_local_day_and_median_after_three_days(self):
        for day, duration in enumerate((60, 180, 120)):
            at = SLOT+day*86400
            self.start(at)
            samples = self.poll(at+duration, 21.5)
            self.start(at)
            self.assertEqual(samples, self.poll(at+180, 21.6))
        info = dict(temperature=21., target=19., next_target=21.5,
                    remaining_s=1800, next_at=SLOT+3*86400)
        plan = estimate(samples, info["next_at"]-1800, info)
        self.assertEqual((plan["mornings"], plan["median_s"]), (3, 120))
