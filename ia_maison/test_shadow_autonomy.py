import unittest

import house_control as h
from shadow_autonomy import AutonomousReplay
from test_circuit_c import CircuitFixture, SCHEDULE, cold, iso


class AutonomousTest(CircuitFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.losses = set()
        self.reopen()

    def reopen(self):
        self.house = AutonomousReplay(self.path.parent, SCHEDULE)
        self.actions = self.house.backend.commands

    def deliver_flow(self, acquired_at, **kwargs):
        if (acquired_at-self.origin)/60 in self.losses:
            self.rows.pop(h.FLOW_PROOF, None)
        else:
            super().deliver_flow(acquired_at, **kwargs)

    def advance_to(self, first, last):
        for minute in range(first, last+1):
            self.tick(minute)
            self.assertIsNone(self.house.error)
            if self.actions:
                return minute

    def test_explicit_opt_in_survives_restart_and_a_day_then_restores_on_deficit(self):
        self.assertIsNone(self.advance_to(0, 65))
        self.assertFalse(self.house.enabled)
        self.house.activate(self.last_tick)
        self.reopen()
        self.assertTrue(self.house.enabled)
        self.origin += 26*3600
        self.cycles.clear()
        self.rows[SCHEDULE]["attributes"]["next_event"] = iso(self.origin+9*3600)
        start = self.advance_to(0, 80)
        self.assertIsNotNone(start, self.house.explanation)
        self.assertEqual(self.actions[0]["target"], 225)
        self.pending = self.actions[0]
        self.apply_command()
        self.tick(start+1)
        self.assertEqual(self.house.data["phase"], "active")
        cold(self.rows, "climate.entree", 20.8)
        self.tick(start+2)
        self.assertEqual([c["target"] for c in self.actions], [225, 230])
        self.assertEqual(self.actions[-1]["owner"], self.actions[0]["id"])
        self.pending = self.actions[-1]
        self.apply_command()
        self.tick(start+3)
        self.assertEqual(self.house.data["phase"], "idle")
        self.assertEqual(self.proof["zone_c_day"], 23.)
        self.assertEqual(self.house.data["circuit_c"]["day"]["failures"][-1]["reason"], "confort_degrade")

    def test_gaps_preserve_evidence_through_dispatch_and_confirmation(self):
        self.house.activate(self.origin)
        self.losses = {15, 25}
        start = self.advance_to(0, 80)
        self.assertIsNotNone(start, self.house.explanation)
        self.assertEqual(self.house.explanation["unknown_s"], 360)
        self.assertEqual(self.actions[0]["target"], 225)
        self.pending = self.actions[0]
        self.apply_command()
        self.tick(start+1)
        self.assertEqual(self.house.data["phase"], "active")
        self.assertEqual(start, 60)
        self.assertEqual(self.house.circuit_trial.before_cycles["cycles"], 3)
        self.assertEqual([(c["start"]-self.origin)/60 for c in self.house.circuit_cycles],
                         [0, 30, 40, 50])

    def test_expired_supervised_ledger_never_enables_autonomy(self):
        self.house.store(supervised_circuit_trial=dict(
            state="expired", armed_at=self.origin-86401, arm_expires_at=self.origin-1))
        self.reopen()
        with self.assertRaises(ValueError):
            self.house.activate(self.origin)
        self.assertIsNone(self.advance_to(0, 65))

    def test_manual_intervention_after_confirmation_is_preserved(self):
        self.house.activate(self.origin)
        start = self.advance_to(0, 65)
        self.pending = self.actions[0]
        self.apply_command()
        self.tick(start+1)
        self.proof.update(zone_c_day=22., zone_c_owners={})
        self.rows[h.DAY]["state"] = "22"
        self.tick(start+2)
        self.assertEqual(self.house.data["phase"], "attention")
        self.assertEqual(len(self.actions), 1)

    def test_missing_flow_at_final_read_prevents_dispatch(self):
        self.house.activate(self.origin)
        self.assertIsNone(self.advance_to(0, 50))
        original = self.house.step
        def reread():
            return {k:v for k,v in self.rows.items() if k != h.FLOW_PROOF}
        def step(rows, clean, now, **kwargs):
            return original(rows, clean, now, reread=reread, **kwargs)
        self.house.step = step
        self.tick(51)
        self.assertIsNone(self.house.error)
        self.assertEqual(self.house.explanation["candidate"], 22.5)
        self.assertEqual(self.house.data["phase"], "idle")
        self.assertFalse(self.actions)

    def test_restart_after_unconfirmed_order_does_not_repeat_it(self):
        self.house.activate(self.origin)
        start = self.advance_to(0, 65)
        self.assertEqual(self.house.data["phase"], "pending")
        self.reopen()
        self.tick(start+5)
        self.assertEqual(self.house.data["phase"], "attention")
        self.assertFalse(self.actions)

    def test_deactivation_keeps_owned_return_pending_during_hot_water_priority(self):
        self.house.activate(self.origin)
        start = self.advance_to(0, 65)
        self.pending = self.actions[0]
        self.apply_command()
        self.tick(start+1)
        self.house.deactivate(self.last_tick)
        self.proof["hot_water_pump"] = "on"
        self.tick(start+2)
        self.assertEqual(len(self.actions), 1)
        self.proof["hot_water_pump"] = "off"
        self.tick(start+3)
        self.assertEqual([a["target"] for a in self.actions], [225, 230])
        self.pending = self.actions[-1]
        self.apply_command()
        self.tick(start+4)
        self.assertFalse(self.house.enabled)
        self.reopen()
        self.assertFalse(self.house.enabled)

    def prepare_later_comfort(self, start="13:30", temperature=20.):
        self.test_zone = next(eid for eid in h.DANFOSS if eid != h.SALON)
        room = self.rows[self.test_zone]["attributes"]
        room.update(temperature=19., away_setpoint=19., current_temperature=temperature,
                    schedule={d: [start+"-22:00"] for d in h.DAYS})
        self.house.activate(self.origin)
        return room

    def test_upcoming_comfort_prevents_reduction_without_changing_targets(self):
        room = self.prepare_later_comfort()
        self.assertIsNone(self.advance_to(0, 60))
        self.assertEqual(self.house.explanation["reason"], "remontee_programmee_a_preserver")
        self.assertEqual(self.house.protected[self.test_zone]["deficit"], 1.5)
        self.assertEqual(room["temperature"], 19.)
        self.assertEqual(room["at_home_setpoint"], 21.5)

    def test_future_target_already_reached_does_not_veto(self):
        self.prepare_later_comfort(temperature=21.6)
        self.assertEqual(self.advance_to(0, 60), 51)

    def test_imminent_comfort_restores_confirmed_step_before_program_change(self):
        self.prepare_later_comfort(start="14:30")
        self.assertEqual(self.advance_to(0, 55), 51)
        self.pending = self.actions[0]
        self.apply_command()
        for minute in range(52, 60):
            self.tick(minute)
            self.assertEqual(len(self.actions), 1)
        self.tick(60)
        self.assertEqual([a["target"] for a in self.actions], [225, 230])
        self.assertEqual(self.house.data["reason"], "remontee_programmee_a_preserver")
        self.assertEqual(self.actions[1]["owner"], self.actions[0]["id"])
        self.pending = self.actions[-1]
        self.apply_command()
        self.tick(61)
        self.assertEqual(self.house.data["phase"], "idle")
