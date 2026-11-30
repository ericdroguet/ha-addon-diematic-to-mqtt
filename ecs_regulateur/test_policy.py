import unittest
from dataclasses import asdict
from policy import Cycle, Settings, evaluate, restore, unused_recharge, fresh_temperature, rearm_offpeak, suspend_network, resume_budget, resume_ready

class PolicyTest(unittest.TestCase):
    def setUp(self):
        self.c = Cycle()
        self.s = Settings()
    def run_at(self, now=100, temp=47, color="blanc", period="hp", pump="off", allowed=True):
        return evaluate(self.c, self.s, now=now, temp=temp, color=color, period=period,
                        pump=pump, allowed=allowed)
    def arm(self):
        self.run_at()
        self.assertTrue(self.run_at(now=200, temp=50).electric)
    def test_network_suspend_preserves_deadline(self):
        self.arm()
        self.assertTrue(suspend_network(self.c, self.s, now=300, temp=52, pump="off", color="rouge", period="hc"))
        self.assertEqual((self.c.phase, self.c.started, self.c.deadline, self.c.suspended_at),
                         ("suspended", 200, 7400, 300))
        self.assertTrue(suspend_network(self.c, self.s, now=400, temp=52, pump="off", color="rouge", period="hc"))
        self.assertEqual(self.c.suspended_at, 300)
        self.assertFalse(resume_budget(self.c, self.s, 7340, 52, "off", "rouge", "hc"))
        self.assertFalse(resume_budget(self.c, self.s, 400, 55, "off", "rouge", "hc"))
        self.assertFalse(resume_budget(self.c, self.s, 400, 52, "on", "rouge", "hc"))
        self.assertFalse(resume_budget(self.c, self.s, 400, 52, "off", "rouge", "hp"))
        self.c.resumed = True
        self.assertFalse(resume_budget(self.c, self.s, 400, 52, "off", "rouge", "hc"))

    def test_network_resume_requires_fresh_off_zero_and_no_pending_cut(self):
        self.arm()
        suspend_network(self.c, self.s, now=300, temp=52, pump="off", color="rouge", period="hc")
        rec = {"switch.chauffe_eau": {"state": "off", "last_reported": "1970-01-01T00:05:10+00:00"},
               "sensor.chauffe_eau_puissance": {"state": "0", "last_reported": "1970-01-01T00:05:10+00:00"},
               "timer.ecs_hybride_limite": {"state": "idle"},
               "timer.ecs_netatmo_pause_coupure": {"state": "idle"},
               "script.ecs_netatmo_coupure": {"state": "off"}}
        self.assertTrue(resume_ready(self.c, rec, 320))
        self.assertFalse(resume_ready(self.c, rec, 500))
        rec["sensor.chauffe_eau_puissance"]["state"] = "2400"
        self.assertFalse(resume_ready(self.c, rec, 320))
        rec["sensor.chauffe_eau_puissance"]["state"] = "0"
        rec["timer.ecs_netatmo_pause_coupure"]["state"] = "active"
        self.assertFalse(resume_ready(self.c, rec, 320))
        rec["timer.ecs_netatmo_pause_coupure"]["state"] = "idle"
        rec["switch.chauffe_eau"]["last_reported"] = "1970-01-01T00:04:59+00:00"
        self.assertFalse(resume_ready(self.c, rec, 320))

    def test_tariff(self):
        for color in ("bleu", "blanc", "rouge"):
            for period in ("hp", "hc"):
                self.c = Cycle()
                p = self.run_at(color=color, period=period)
                self.assertEqual(p.fuel_target, 55 if color == "rouge" and period == "hp" else 50)
                self.assertEqual(self.run_at(now=200, temp=50, color=color, period=period).electric,
                                 not (color == "rouge" and period == "hp"))
    def test_max_duration_and_no_restart(self):
        self.arm()
        self.assertTrue(self.run_at(now=7399, temp=52).electric)
        self.assertFalse(self.run_at(now=7400, temp=52).electric)
        self.assertFalse(self.run_at(now=7500, temp=52).electric)
        self.run_at(now=7600, temp=47)
        self.assertTrue(self.run_at(now=7700, temp=50).electric)
    def test_target(self):
        self.arm()
        self.assertFalse(self.run_at(now=300, temp=55).electric)
        self.assertFalse(self.run_at(now=400, temp=54).electric)
    def test_tariff_interrupt(self):
        self.arm()
        self.assertFalse(self.run_at(now=300, temp=52, color="rouge").electric)
        self.assertFalse(self.run_at(now=400, temp=52, color="rouge", period="hc").electric)
    def test_pump_and_invalid(self):
        self.run_at()
        self.assertFalse(self.run_at(now=200, temp=50, pump="on").electric)
        self.assertTrue(self.run_at(now=300, temp=50).electric)
        self.assertFalse(self.run_at(now=400, temp=None).electric)
        self.assertFalse(self.run_at(now=500, temp=52).electric)
    def test_restart(self):
        self.arm()
        self.c = restore(asdict(self.c), 400, self.s)
        self.assertEqual(self.run_at(now=400, temp=52).remaining_seconds, 7000)
        self.c = restore(asdict(self.c), 7401, self.s)
        self.assertFalse(self.run_at(now=7401, temp=52).electric)
    def test_start_mid_cycle(self):
        self.assertFalse(self.run_at(temp=52).electric)
    def test_permission(self):
        self.arm()
        self.assertFalse(self.run_at(now=300, temp=52, allowed=False).electric)
    def test_clock_reverse(self):
        self.arm()
        self.c = restore(asdict(self.c), 100, self.s)
        self.assertFalse(self.run_at(now=100, temp=52).electric)

    def test_overshoot_before_complement(self):
        self.run_at()
        self.assertFalse(self.run_at(now=200, temp=51, pump="on").electric)
        self.assertTrue(self.run_at(now=300, temp=52, pump="off").electric)

    def test_legacy_recharge_proof(self):
        records = {"switch.chauffe_eau": {"state": "off", "last_changed": "1970-01-01T00:01:00+00:00"},
                   "timer.ecs_hybride_limite": {"state": "idle", "last_changed": "1970-01-01T00:01:00+00:00"},
                   "sensor.chauffe_eau_puissance": {"state": "0"}}
        cold = {"state": "47.9", "last_changed": "1970-01-01T00:02:00+00:00"}
        hot = {"state": "55", "last_changed": "1970-01-01T00:03:00+00:00"}
        self.assertTrue(unused_recharge(records, [cold], now=200))
        self.assertFalse(unused_recharge(records, [cold, hot], now=200))
        records["timer.ecs_hybride_limite"]["last_changed"] = "1970-01-01T00:02:30+00:00"
        self.assertFalse(unused_recharge(records, [cold], now=200))

    def test_constant_temperature_and_stale_heartbeat(self):
        now = 600
        records = {"sensor.hot_water_temp": {"state": "50.5", "last_reported": "1970-01-01T00:01:00+00:00"},
                   "sensor.heater_datetime": {"state": "01/01/1970 01:10", "last_reported": "1970-01-01T00:09:50+00:00"}}
        self.assertEqual(fresh_temperature(records, now), 50.5)
        self.assertIsNone(fresh_temperature(records, now+130))
        records["sensor.hot_water_temp"]["state"] = "unavailable"
        self.assertIsNone(fresh_temperature(records, now))

    def test_new_offpeak_complement(self):
        from datetime import datetime
        now = datetime.fromisoformat("2026-11-30T22:17:00+01:00").timestamp()
        rec = {"sensor.calendrier_tempo_periode": {"state": "hc"},
               "switch.chauffe_eau": {"state": "off"},
               "timer.ecs_hybride_limite": {"state": "idle"},
               "sensor.chauffe_eau_puissance": {"state": "0"},
               "timer.ecs_netatmo_pause_coupure": {"state": "idle"},
               "script.ecs_netatmo_coupure": {"state": "off"},
               "input_datetime.ecs_debut_chauffe": {"attributes": {"timestamp": now - 86400}}}
        self.c.reason = "redémarrage : ancien complément non repris"
        self.assertTrue(rearm_offpeak(self.c, rec, now=now, temp=52.4))
        self.assertFalse(self.run_at(now=now, temp=52.4, color="rouge", period="hc", pump="on").electric)
        self.assertTrue(self.run_at(now=now+300, temp=52.4, color="rouge", period="hc").electric)
        self.run_at(now=now+7500, temp=52.4, color="rouge", period="hc")
        self.c.reason = "désactivé ou garde-fou"
        self.assertFalse(rearm_offpeak(self.c, rec, now=now+7500, temp=52.4))
        self.c = Cycle(reason="redémarrage : ancien complément non repris")
        rec["input_datetime.ecs_debut_chauffe"]["attributes"]["timestamp"] = now
        self.assertFalse(rearm_offpeak(self.c, rec, now=now+600, temp=52.4))
        rec["input_datetime.ecs_debut_chauffe"]["attributes"]["timestamp"] = now-86400
        rec["switch.chauffe_eau"]["state"] = "on"
        self.assertFalse(rearm_offpeak(self.c, rec, now=now, temp=52.4))
        rec["switch.chauffe_eau"]["state"] = "off"
        self.assertFalse(rearm_offpeak(self.c, rec, now=now-3600, temp=52.4))
        self.c.reason = "durée électrique maximale"
        self.assertFalse(rearm_offpeak(self.c, rec, now=now, temp=52.4))

class BudgetTest(unittest.TestCase):
    def setUp(self):
        from policy import HeatBudget, offpeak_window
        self.b = HeatBudget(started=100, deadline=7300, slot=offpeak_window(100).date().isoformat())
        self.s = Settings()
    def decide(self, now=200, temp=52, color="blanc", period="hp", pump="off", valid=True):
        from policy import budget_decision
        return budget_decision(self.b, self.s, now=now, temp=temp, color=color,
                               period=period, pump=pump, valid=valid)
    def test_suspend_resume_same_deadline(self):
        self.assertTrue(self.decide().electric)
        self.assertFalse(self.decide(now=300, valid=False).electric)
        self.assertTrue(self.decide(now=400).electric)
        self.assertEqual(self.b.deadline, 7300)
        self.assertFalse(self.decide(now=7300).electric)
        self.assertFalse(self.decide(now=7400).electric)
    def test_guards(self):
        self.assertFalse(self.decide(color="rouge").electric)
        self.assertTrue(self.decide(color="rouge", period="hc").electric)
        self.assertFalse(self.decide(pump="on").electric)
        self.assertFalse(self.decide(temp=55).electric)
        self.assertFalse(self.decide(temp=54).electric)
    def test_new_recharge(self):
        self.decide(now=7300)
        self.assertFalse(self.decide(now=7400, temp=47).electric)
        self.assertIsNone(self.b.deadline)
        self.assertTrue(self.decide(now=7500, temp=50).electric)
    def test_migration(self):
        from policy import recover_timer
        timers=[{"state":"active","last_changed":"2026-11-30T22:40:27+01:00",
                 "attributes":{"finishes_at":"2026-11-30T23:39:26+00:00"}}]
        switches=[{"state":"on","last_changed":"2026-11-30T22:40:28+01:00"},
                  {"state":"unavailable","last_changed":"2026-11-30T23:02:28+01:00"}]
        temps=[{"state":"54.4","last_changed":"2026-12-01T00:03:14+01:00"}]
        from datetime import datetime
        now=datetime.fromisoformat("2026-12-01T00:15:00+01:00").timestamp()
        b=recover_timer([timers,switches,temps],now,self.s)
        self.assertIsNotNone(b)
        self.assertEqual(b.deadline,datetime.fromisoformat("2026-12-01T00:39:26+01:00").timestamp())
        self.assertIsNone(recover_timer([timers,switches,temps],b.deadline,self.s))
        self.assertIsNone(recover_timer([timers,switches[:1],temps],now,self.s))

if __name__ == "__main__":
    unittest.main()
