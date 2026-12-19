import unittest

import house_control as h
from shadow_autonomy import AutonomousReplay
from test_circuit_c import CircuitFixture, SCHEDULE, cold


class CollectiveTest(CircuitFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.house = AutonomousReplay(self.path.parent, SCHEDULE, collective=True)
        self.house.activate(self.origin)
        self.actions = self.house.backend.commands
        self.voters = [e for e in h.DANFOSS if e != h.SALON][:3]
        for eid in self.voters:
            cold(self.rows, eid)
        self.proof.update(zone_c_target_temp=42., zone_c_departure_temp=42.)

    def run_to(self, start, end):
        for minute in range(start, end+1):
            self.tick(minute)
            self.assertIsNone(self.house.error)

    def start_raise(self):
        self.run_to(0, 50)
        self.assertFalse(self.actions)
        self.tick(51)
        self.assertEqual([a["target"] for a in self.actions], [235], self.house.explanation)
        self.pending = self.actions[0]
        self.apply_command()
        self.proof.update(zone_c_target_temp=43.5, zone_c_departure_temp=43.5)
        self.tick(52)
        self.assertEqual(self.house.data["phase"], "active")

    def test_raise(self):
        self.start_raise()
        for eid in self.voters:
            cold(self.rows, eid, 21.3)
        self.run_to(53, 230)
        self.assertEqual(self.house.data["circuit_c"]["day"]["value"], 23.5)
        self.assertEqual(len(self.actions), 1)

    def test_no_response(self):
        self.start_raise()
        for minute in range(53, 236):
            self.tick(minute)
            if len(self.actions)>1:
                break
        self.assertEqual([a["target"] for a in self.actions], [235, 230])
        self.pending = self.actions[-1]
        self.apply_command()
        self.tick(minute+1)
        self.assertEqual(self.house.data["phase"], "idle")

    def test_two_votes_insufficient(self):
        cold(self.rows, self.voters[-1], 21.5)
        self.run_to(0, 65)
        self.assertFalse(self.actions)

    def test_overheated_zone(self):
        self.rows[h.SALON]["attributes"]["current_temperature"] = 22.
        self.run_to(0, 65)
        self.assertFalse(self.actions)

    def test_no_boiler_reserve(self):
        self.proof.update(boiler_temp=75.)
        self.run_to(0, 65)
        self.assertFalse(self.actions)

    def test_default_stays_bounded(self):
        self.house = AutonomousReplay(self.path.parent, SCHEDULE)
        self.run_to(0, 65)
        self.assertFalse(self.house.backend.commands)

    def test_missing_flow_at_departure(self):
        self.run_to(0, 50)
        self.deliver_flow = lambda now: self.rows.pop(h.FLOW_PROOF, None)
        self.tick(51)
        self.assertFalse(self.actions)
