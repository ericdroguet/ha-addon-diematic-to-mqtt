import unittest

import house_control as h
from test_circuit_c import CircuitFixture
from test_house_control import Fake, cold


class CircuitDecisionTest(CircuitFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.local = Fake()
        self.backend.write = self.local.write
        self.backend.read_confirmation = self.local.read_confirmation
        self.voters = list(h.DANFOSS)[:3]

    def test_retained_reduction_reassesses_current_comfort_and_dispatches_local_action(self):
        self.start_trial()
        for minute in range(47, 137):
            self.tick(minute)
        retained = self.house.data["circuit_c"]["day"]["validated"]
        cold(self.rows, self.voters[0], 20.4)
        first = self.tick(137)["decision"]["adaptive_circuit"]
        self.assertEqual(first["last_trial_at"], retained["at"])
        self.assertEqual(first["comfort"], "a_reevaluer")
        for minute in range(138, 142):
            self.tick(minute)
        self.assertEqual(self.local.actions, [(self.voters[0], 22., 21.5)])
        self.assertEqual([cmd["target"] for cmd in self.actions], [225])

    def test_changed_context_with_fresh_common_deficit_can_raise_verified_step_again(self):
        for room in self.voters:
            cold(self.rows, room)
        self.proof.update(zone_c_target_temp=39.,zone_c_departure_temp=39.)
        for minute in range(46):
            self.tick(minute)
        self.assertEqual(self.actions[0]["target"], 235)
        self.apply_command()
        self.proof.update(zone_c_target_temp=40.5,zone_c_departure_temp=40.5)
        self.tick(46)
        for room in self.voters:
            cold(self.rows, room, 21.3)
        for minute in range(47, 137):
            self.tick(minute)
        self.assertEqual(self.house.data["circuit_c"]["day"]["value"], 23.5)
        self.rows[h.WILO+"consigne_bus_relative"]["state"] = "67"
        self.proof["ext_temp"] = 1.5
        for room in self.voters:
            cold(self.rows, room, 20.5)
        for minute in range(137, 182):
            self.tick(minute)
        self.assertEqual(len(self.actions), 1)
        decision = self.tick(182)["decision"]
        self.assertEqual(decision["reason"], "deficit_collectif_confirme")
        self.assertEqual([cmd["target"] for cmd in self.actions], [235, 240])
        self.assertEqual(self.actions[-1]["owner"], self.actions[0]["id"])
        self.assertEqual(self.local.actions, [])

    def test_comfort_can_be_reobserved_after_change_without_promoting_old_energy(self):
        self.start_trial()
        for minute in range(47, 137):
            self.tick(minute)
        self.rows[h.WILO+"consigne_bus_relative"]["state"] = "67"
        # Comfortable at target, with no margin for another reduction.
        for room in h.DANFOSS:
            self.rows[room]["attributes"]["current_temperature"] = 21.5
        self.assertEqual(self.tick(137)["decision"]["adaptive_circuit"]["comfort"], "a_reevaluer")
        for minute in range(138, 183):
            decision = self.tick(minute)["decision"]
        self.assertEqual(decision["adaptive_circuit"]["comfort"], "observe_dans_le_contexte_actuel")
        self.assertIsNone(decision["adaptive_circuit"]["energy"])
        self.assertEqual([cmd["target"] for cmd in self.actions], [225])

    def test_fresh_collective_vote_with_hot_water_preserves_available_local_correction(self):
        for room in self.voters:
            cold(self.rows, room)
        self.proof.update(zone_c_target_temp=42.,zone_c_departure_temp=42.,boiler_target_temp=73.)
        for minute in range(46):
            self.tick(minute)
        self.assertEqual(self.actions, [])
        self.proof.update(zone_c_target_temp=52.,zone_c_departure_temp=52.,boiler_target_temp=56.)
        decision = self.tick(46)["decision"]
        self.assertEqual(decision["adaptive_circuit"]["reason"], "correction_locale_prioritaire_eau_disponible")
        self.assertEqual(len(self.local.actions), 1)
        self.assertIn(self.local.actions[0][0], self.voters)
        self.assertEqual(self.actions, [])
