"""Chronological comfort evidence for an active circuit C reduction."""

import unittest
from unittest.mock import patch

import house_control as h
from test_circuit_c import CircuitFixture, advance, iso


class ComfortFixture(CircuitFixture):
    def setUp(self):
        super().setUp()
        for room in h.DANFOSS:
            self.rows[room]["attributes"]["current_temperature"] = 21.5

    def report(self, minute, *readings):
        def read(rows, now):
            advance(rows, now)
            for source, temperature, report_minute in readings:
                row = rows[source]
                if source == h.SALON_PROBE:
                    row["state"] = str(temperature)
                else:
                    row["attributes"]["current_temperature"] = temperature
                row["last_updated"] = row["last_reported"] = iso(self.origin + 60 * report_minute)

        with patch("test_circuit_c.advance", side_effect=read):
            self.tick(minute)


class CircuitComfortOrderTest(ComfortFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.start_trial()
        self.auto_probe = False

    def test_old_cold_after_warming_cannot_start_a_ten_minute_deficit(self):
        room = "climate.entree"
        for minute in range(47, 55):
            self.report(minute, (room, 21.3, minute))
        self.report(55, (room, 21.5, 55))
        self.report(56, (room, 21.3, 47))
        for minute in range(57, 67):
            self.report(minute, (room, 21.3, minute))
            self.assertEqual(self.house.data["phase"], "active", minute)
        self.assertIsNone(self.house.data.get("circuit_failure"))
        self.report(67, (room, 21.3, 67))
        self.assertEqual(self.house.data["phase"], "returning")
        self.assertEqual(self.house.data["circuit_failure"], "confort_degrade")

    def test_older_warm_report_at_maturity_requires_newer_recovery(self):
        room = "climate.entree"
        for minute in range(47, 134):
            self.tick(minute)
        self.report(134, (room, 21.3, 134))
        self.report(135, (room, 21.3, 134))
        self.report(136, (room, 21.5, 133))
        self.assertEqual(self.house.data["phase"], "active")
        self.report(137, (room, 21.3, 134))
        self.assertEqual(self.house.data["phase"], "active")
        self.assertIsNone(self.house.data.get("circuit_failure"))
        self.report(138, (room, 21.5, 138))
        self.assertEqual(self.house.data["reason"], "palier_circuit_conserve")

    def test_unresolved_report_order_at_original_deadline_restores_without_learning(self):
        room = "climate.entree"
        deadline = self.house.data["order"]["end"]
        due = int((deadline - self.origin - self.house.return_lead) / 60)
        self.cycle_context = "mixed"
        for minute in range(47, due - 2):
            self.tick(minute)
        self.report(due - 2, (room, 21.3, due - 2))
        self.report(due - 1, (room, 21.5, due - 3))
        self.report(due, (room, 21.5, due - 3))
        self.assertEqual(self.house.data["reason"], "confort_non_confirme_fin_essai")
        self.assertEqual(self.house.data["order"]["end"], deadline)
        self.assertEqual([cmd["target"] for cmd in self.actions], [225, 230])
        self.apply_command()
        self.tick(due + 1)
        record = self.house.data["circuit_c"]["day"]
        self.assertEqual(record["failures"], [])
        self.assertIsNone(record["validated"])

    def same_timestamp_at_maturity(self, source, other):
        for minute in range(47, 136):
            self.tick(minute)
        self.report(136, (source, 21.1, 135), (other, 21.5, 136))
        self.assertEqual(self.house.data["phase"], "active")
        # A reread of the original warm report and updates of the other
        # sensor cannot settle the conflicting measurements at this timestamp.
        self.report(137, (source, 21.5, 135), (other, 21.5, 137))
        self.assertEqual(self.house.data["phase"], "active")
        self.assertIsNone(self.house.data.get("circuit_failure"))
        self.report(138, (source, 21.5, 138), (other, 21.5, 138))
        self.assertEqual(self.house.data["reason"], "palier_circuit_conserve")

    def test_salon_probe_new_value_at_same_timestamp_cannot_prove_loss(self):
        self.same_timestamp_at_maturity(h.SALON_PROBE, h.SALON)

    def test_salon_head_new_value_at_same_timestamp_cannot_prove_loss(self):
        self.same_timestamp_at_maturity(h.SALON, h.SALON_PROBE)

    def test_other_sources_confirmed_large_deficit_still_triggers_return(self):
        for minute in range(47, 55):
            self.tick(minute)
        self.report(55, (h.SALON, 21.5, 53), (h.SALON_PROBE, 21.1, 55))
        self.assertEqual(self.house.data["phase"], "returning")
        self.assertEqual(self.house.data["circuit_failure"], "confort_degrade")

class CircuitInitialComfortTest(ComfortFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        for minute in range(46):
            self.tick(minute)
        self.assertEqual(self.house.data["phase"], "pending")
        self.apply_command()
        self.auto_probe = False

    def test_independent_sensor_returning_after_confirmation_is_included(self):
        # The two sources disagree when the write is confirmed. On the first
        # active tick, agreement returns and only the independent sensor is cold.
        self.report(46, (h.SALON, 22.4, 46), (h.SALON_PROBE, 21.5, 46))
        self.assertEqual(self.house.data["phase"], "active")
        self.report(47, (h.SALON, 21.5, 47), (h.SALON_PROBE, 21.1, 47))
        self.assertEqual(self.house.data["phase"], "returning")
        self.assertEqual([cmd["target"] for cmd in self.actions], [225, 230])

    def test_first_cold_report_older_than_dispatch_is_not_an_immediate_loss(self):
        room = "climate.entree"
        self.report(46, (room, 21.1, 44.5))
        self.report(47, (room, 21.1, 44.5))
        self.assertEqual(self.house.data["phase"], "active")
        self.assertIsNone(self.house.data.get("circuit_failure"))
        self.report(48, (room, 21.5, 48))
        self.assertEqual([cmd["target"] for cmd in self.actions], [225])

    def test_large_deficit_received_before_confirmation_triggers_guarded_return(self):
        room = "climate.entree"
        self.report(46, (room, 21.1, 45.5))
        self.assertEqual(self.house.data["phase"], "active")
        self.report(47, (room, 21.1, 45.5))
        self.assertEqual(self.house.data["phase"], "returning")
        self.assertIsNone(self.house.data.get("circuit_failure"))
        self.assertEqual([cmd["target"] for cmd in self.actions], [225, 230])
