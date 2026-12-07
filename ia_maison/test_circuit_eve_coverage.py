import copy
import unittest

import house_control as h
from test_circuit_c import CircuitFixture
from test_house_control import advance, cold, eve


class EveCoverageTest(CircuitFixture, unittest.TestCase):
    def assert_missing_after_restart(self, first_minute):
        self.restart()
        for minute in range(first_minute, first_minute + 47):
            decision = self.tick(minute)["decision"]["adaptive_circuit"]
        self.assertIn(h.EVE, decision["rooms_missing"])
        self.assertEqual(self.actions, [])

    def test_eve_seen_only_before_dispatch_is_required_after_restart(self):
        for minute in range(45):
            self.tick(minute)
        now = self.origin + 45 * 60
        advance(self.rows, now)
        self.deliver_flow(now)
        self.rows[h.WILO + "compteur_vie_module"]["state"] = "22045"
        latest = copy.deepcopy(self.rows)
        eve(latest, t=now, temp=21.8)
        decision = self.house.step(self.rows, {}, now, reread=lambda:latest, cycles=self.cycles)["decision"]
        self.assertEqual(decision["dispatch_blocker"], "decision_circuit_modifiee_a_la_relecture")
        self.assertEqual(self.actions, [])
        self.assert_missing_after_restart(46)

    def test_observation_without_either_pilot_records_eve_for_next_start(self):
        self.house = h.Coordinator(self.path, self.backend, enabled=False)
        observation = copy.deepcopy(self.rows)
        eve(observation, t=self.origin, temp=21.8)
        self.house.step(observation, {}, self.origin)
        self.assertEqual(self.actions, [])
        self.assert_missing_after_restart(1)

    def test_first_sighting_while_restoring_does_not_block_attributed_return(self):
        self.start_trial()
        now = self.origin + 47 * 60
        cold(self.rows, "climate.entree", 20.8)
        advance(self.rows, now)
        latest = copy.deepcopy(self.rows)
        eve(latest, t=now, temp=21.8)
        self.house.step(self.rows, {}, now, reread=lambda:latest, cycles=self.cycles)
        self.assertEqual([cmd["target"] for cmd in self.actions], [225, 230])
        self.assertEqual(self.actions[-1]["owner"], self.actions[0]["id"])
        self.apply_command()
        decision = self.tick(48)["decision"]["adaptive_circuit"]
        self.assertEqual(self.house.data["phase"], "idle")
        self.assertIn(h.EVE, decision["rooms_missing"])

    def test_observation_preserves_unreadable_journal(self):
        self.path.write_bytes(b"{broken")
        self.restart()
        eve(self.rows, t=self.origin, temp=21.8)
        self.tick(0)
        self.assertEqual(self.house.data["reason"], "journal_illisible_preserve")
        self.assertEqual(self.path.read_bytes(), b"{broken")
        self.assertEqual(self.actions, [])
