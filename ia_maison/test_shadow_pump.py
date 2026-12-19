import unittest

import house_control as h
from shadow_autonomy import AutonomousReplay
from test_circuit_c import CircuitFixture, SCHEDULE, cold


class PumpTest(CircuitFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.house = AutonomousReplay(self.path.parent, SCHEDULE, pump=True)
        self.house.activate(self.origin)
        self.level = "base"
        self.attach()

    def attach(self):
        step = self.house.step
        self.house.step = lambda *args, **kw: step(*args, **kw, pump_level=self.level)

    def simulate(self, start, end):
        for minute in range(start, end+1):
            self.tick(minute)
            self.assertIsNone(self.house.error)
            self.assertFalse(self.house.backend.commands)
        return self.house.data["pump_experiment"]

    def trial(self, watts=30):
        state = self.simulate(0, 36)
        self.assertEqual(state["phase"], "trial", state)
        self.assertEqual(self.house.pump.commands, [(self.origin+36*60,"lower")])
        self.level = "lower"
        self.rows[h.WILO+"puissance_electrique"]["state"] = str(watts)

    def test_isolated_trial(self):
        self.trial()
        state = self.simulate(37, 82)
        self.assertEqual(state["result"], "favorable")
        self.assertEqual((state["watts_before"],state["watts_after"]), (37,30))
        self.assertEqual(self.house.pump.commands[-1][1], "base")
        self.level = "base"
        self.assertEqual(self.simulate(83,83)["phase"], "closed")

    def test_unconfirmed(self):
        self.trial()
        self.level = None
        self.assertEqual(self.simulate(37,40)["phase"], "uncertain")
        self.assertEqual(len(self.house.pump.commands), 1)

    def test_comfort(self):
        self.trial()
        cold(self.rows, next(iter(h.DANFOSS)), 21.4)
        self.assertEqual(self.simulate(37,37)["result"], "defavorable")

    def test_no_gain(self):
        self.trial(37)
        self.assertEqual(self.simulate(37,82)["result"], "non_concluant")

    def test_interruption(self):
        self.trial()
        self.house = AutonomousReplay(self.path.parent, SCHEDULE, pump=True)
        self.attach()
        self.assertEqual(self.simulate(37,37)["phase"], "returning")
        self.assertEqual(self.house.pump.commands, [(self.origin+37*60,"base")])

    def test_water_priority(self):
        self.trial()
        self.proof["hot_water_pump"] = "on"
        self.assertEqual(self.simulate(37,37)["result"], "non_concluant")

    def test_no_level(self):
        self.level = None
        self.simulate(0,40)
        self.assertFalse(self.house.pump.commands)

    def test_return_without_confirmation_stays_uncertain(self):
        self.trial()
        self.simulate(37,82)
        self.assertEqual(self.simulate(83,90)["phase"], "uncertain")
        self.assertEqual(len(self.house.pump.commands), 2)

    def test_stale_flow(self):
        self.trial()
        self.deliver_flow = lambda now: self.rows.pop(h.FLOW_PROOF, None)
        self.assertEqual(self.simulate(37,37)["phase"], "returning")

    def test_context_change(self):
        self.trial()
        self.proof["ext_temp"] += 1
        self.assertEqual(self.simulate(37,37)["result"], "non_concluant")
