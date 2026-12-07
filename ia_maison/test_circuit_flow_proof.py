"""Circuit C consumes the Wilo meter's acquisition, independently of HA delivery time."""
from contextlib import contextmanager
from copy import deepcopy
import json
import unittest
from unittest.mock import Mock, patch

import house_control as h
from test_circuit_c import CircuitFixture, advance, iso
from test_house_control import put


PROOF_ENTITY = "sensor.wilo_circuit_c_preuve_debit"
SESSION_A = "aaaaaaaa000040008000000000000001"
SESSION_B = "bbbbbbbb000040008000000000000002"


def wire_sample(acquired_at, sequence, session=SESSION_A, value=2.4):
    return {"value": value, "acquired_at": iso(acquired_at).replace("+00:00", "Z"),
            "session": session, "sequence": sequence}


class CircuitFlowProofTest(CircuitFixture, unittest.TestCase):
    def observe(self, seconds, acquisition, *, reread=None, scalar_report_at=None):
        """Both HA deliveries, the Diematic read and the life counter look new."""
        now = self.origin + seconds
        advance(self.rows, now)
        if scalar_report_at is not None:
            self.rows[h.FLOW].update(last_reported=iso(scalar_report_at), last_updated=iso(scalar_report_at))
        self.rows[h.WILO + "compteur_vie_module"]["state"] = str(22000 + int(seconds))
        if acquisition is None:
            self.rows.pop(PROOF_ENTITY, None)
        else:
            put(self.rows, PROOF_ENTITY, json.dumps(acquisition), t=now)
        reply = self.house.step(self.rows, {}, now, reread=reread, cycles=self.cycles)
        self.assertIsNone(self.house.error)
        self.flow_decision = reply["decision"]["adaptive_circuit"]["reason"]
        return reply

    def stop(self):
        self.proof["zone_c_pump"] = "off"
        self.observe(0, wire_sample(self.origin, 20))
        self.proof["zone_c_pump"] = "on"
        self.assertEqual(self.flow_decision, "circulation_c_arretee_par_diematic")

    def assert_waiting_for_flow(self):
        self.assertIn(self.flow_decision, ("reprise_wilo_en_attente", "preuve_debit_wilo_non_confirmee"))
        self.assertEqual(self.actions, [])

    def assert_collecting_reference(self):
        self.assertEqual(self.flow_decision, "attente_reference_confort_eau_et_cycles")

    def test_equal_values_in_successive_acquisitions_reestablish_flow(self):
        self.stop()
        self.observe(20, wire_sample(self.origin + 20, 21))
        self.assert_waiting_for_flow()
        self.observe(40, wire_sample(self.origin + 40, 22))
        self.assert_collecting_reference()
        self.assertEqual(self.actions, [])

    def test_fresh_source_acquisitions_do_not_require_new_reports_of_a_constant_scalar(self):
        self.stop()
        for seconds, sequence in ((20, 21), (40, 22)):
            self.observe(seconds, wire_sample(self.origin + seconds, sequence),
                         scalar_report_at=self.origin - 600)
        self.assert_collecting_reference()
        self.assertEqual(self.actions, [])

    def test_same_sample_redelivered_with_fresh_ha_and_counter_never_counts_twice(self):
        self.stop()
        acquisition = wire_sample(self.origin + 20, 21)
        for seconds in (20, 35, 50):
            self.observe(seconds, acquisition)
            self.assert_waiting_for_flow()
        self.observe(65, wire_sample(self.origin + 65, 22))
        self.assert_collecting_reference()
        self.assertEqual(self.actions, [])

    def test_older_sequence_cannot_supply_a_second_sample_even_with_a_new_time(self):
        self.stop()
        self.observe(20, wire_sample(self.origin + 20, 22))
        self.observe(30, wire_sample(self.origin + 30, 21))
        self.assert_waiting_for_flow()
        self.observe(40, wire_sample(self.origin + 40, 22))
        self.assert_waiting_for_flow()
        self.assertEqual(self.actions, [])

    def test_increasing_sequence_cannot_supply_an_older_acquisition_time(self):
        self.stop()
        self.observe(20, wire_sample(self.origin + 20, 21))
        self.observe(40, wire_sample(self.origin + 12, 22))
        self.assert_waiting_for_flow()
        self.assertEqual(self.actions, [])

    def test_acquisitions_exactly_120_seconds_old_are_still_eligible(self):
        self.stop()
        self.observe(140, wire_sample(self.origin + 20, 21))
        self.assert_waiting_for_flow()
        self.observe(160, wire_sample(self.origin + 40, 22))
        self.assert_collecting_reference()
        self.assertEqual(self.actions, [])

    def test_acquisitions_121_seconds_old_fail_even_if_both_advance(self):
        self.stop()
        self.observe(141, wire_sample(self.origin + 20, 21))
        self.observe(161, wire_sample(self.origin + 40, 22))
        self.assert_waiting_for_flow()
        self.assertEqual(self.actions, [])

    def build_reference_with_one_cached_poll(self, acquisition_age):
        for minute in range(43):
            self.tick(minute)
        # Diematic, HA and the life counter still advance every minute. At
        # minute 44 HA delivers the SAME, still-fresh acquisition as at 43.
        elapsed = 43 * 60 - acquisition_age
        raw = json.dumps(wire_sample(self.origin + elapsed, 1 + elapsed))
        with patch.object(self, "deliver_flow", side_effect=lambda now: put(self.rows, PROOF_ENTITY, raw, t=now)):
            self.tick(43)
            self.tick(44)
        self.assertEqual(self.actions, [])

    def test_fresh_packet_after_unseen_121_second_gap_requires_a_new_reference(self):
        self.build_reference_with_one_cached_poll(acquisition_age=1)
        # At 45 the new packet is current. The controller never polled an
        # expired packet, but the prior and current acquisitions are 121 s apart.
        decision = self.tick(45)["decision"]["adaptive_circuit"]
        self.assertEqual(self.actions, [])
        self.assertIn(decision["reason"], ("preuve_debit_wilo_non_confirmee", "reprise_wilo_en_attente"))
        decision = self.tick(46)["decision"]["adaptive_circuit"]
        self.assertEqual(decision["reason"], "attente_reference_confort_eau_et_cycles")
        for minute in range(47, 91):
            self.tick(minute)
        self.assertEqual(self.actions, [])
        self.tick(91)
        self.assertEqual([cmd["target"] for cmd in self.actions], [225])

    def test_acquisitions_120_seconds_apart_preserve_the_existing_reference(self):
        self.build_reference_with_one_cached_poll(acquisition_age=0)
        self.tick(45)
        self.assertEqual(self.house.data["phase"], "pending")
        self.assertEqual([cmd["target"] for cmd in self.actions], [225])

    def test_pre_stop_acquisitions_delivered_after_the_stop_are_excluded(self):
        self.stop()
        for seconds, acquired, sequence in ((20, -40, 11), (40, -20, 12)):
            self.observe(seconds, wire_sample(self.origin + acquired, sequence))
            self.assert_waiting_for_flow()
        self.observe(60, wire_sample(self.origin + 60, 23))
        self.assert_waiting_for_flow()
        self.observe(80, wire_sample(self.origin + 80, 24))
        self.assert_collecting_reference()

    def test_restart_does_not_join_one_acquisition_before_restart_to_one_after(self):
        self.stop()
        self.observe(20, wire_sample(self.origin + 20, 21))
        self.restart()
        self.observe(30, wire_sample(self.origin + 20, 21))
        self.observe(40, wire_sample(self.origin + 40, 22))
        self.assert_waiting_for_flow()
        self.observe(60, wire_sample(self.origin + 60, 23))
        self.assert_collecting_reference()
        self.assertEqual(self.actions, [])

    def test_two_samples_from_different_publisher_sessions_do_not_establish_flow(self):
        self.stop()
        self.observe(20, wire_sample(self.origin + 20, 21))
        self.observe(40, wire_sample(self.origin + 40, 1, SESSION_B))
        self.assert_waiting_for_flow()
        self.observe(60, wire_sample(self.origin + 60, 2, SESSION_B))
        self.observe(80, wire_sample(self.origin + 80, 3, SESSION_B))
        self.assert_collecting_reference()
        self.assertEqual(self.actions, [])

    def test_delayed_packets_from_retired_publisher_cannot_start_a_reference(self):
        self.stop()
        self.observe(20, wire_sample(self.origin + 20, 21))
        for seconds, sequence in ((40, 1), (60, 2), (80, 3)):
            self.observe(seconds, wire_sample(self.origin + seconds, sequence, SESSION_B))
        self.assert_collecting_reference()
        for receipt, acquired, sequence in ((90, 30, 22), (100, 31, 23)):
            self.observe(receipt, wire_sample(self.origin + acquired, sequence))
            self.assert_waiting_for_flow()

    def test_final_read_vetoes_missing_bad_stale_future_or_inconsistent_proof(self):
        # Each case starts with a separate eligible reference. A final-read
        # veto must not contaminate the following case.
        now = self.origin + 45*60
        cases = {
            "absent": None,
            "malformed": "{invalid",
            "age_121": {"acquired_at": iso(now-121).replace("+00:00", "Z")},
            "future": {"acquired_at": iso(now+1).replace("+00:00", "Z")},
            "value_mismatch": {"value": 1.8},
            "boolean_sequence": {"sequence": True},
            "zero_sequence": {"sequence": 0},
            "non_uuid_session": {"session": "new-session"},
            "publisher_restart": {"session": SESSION_B, "sequence": 1},
        }
        for defect, changes in cases.items():
            with self.subTest(defect=defect), self.subtest_fixture() as fixture:
                for minute in range(45):
                    fixture.tick(minute)
                advance(fixture.rows, now)
                fixture.rows[h.WILO + "compteur_vie_module"]["state"] = "22045"
                # Match the session of the live fixture before replacing only
                # what the final read reports.
                previous = json.loads(fixture.rows[PROOF_ENTITY]["state"])
                acquisition = wire_sample(now, previous["sequence"] + 1, previous["session"])
                put(fixture.rows, PROOF_ENTITY, json.dumps(acquisition), t=now)
                latest = deepcopy(fixture.rows)
                if changes is None:
                    latest.pop(PROOF_ENTITY)
                elif isinstance(changes, str):
                    latest[PROOF_ENTITY]["state"] = changes
                else:
                    latest[PROOF_ENTITY]["state"] = json.dumps({**acquisition, **changes})
                reread = Mock(return_value=latest)
                fixture.house.step(fixture.rows, {}, now, reread=reread, cycles=fixture.cycles)
                reread.assert_called_once_with()
                self.assertIsNone(fixture.house.error)
                self.assertEqual(fixture.actions, [])
                self.assertEqual(fixture.house.data["phase"], "idle")
                fixture.tick(46)
                self.assertEqual(fixture.actions, [])

    @contextmanager
    def subtest_fixture(self):
        """Use a separate journal and fake bridge for each final-read defect."""
        fixture = type(self)()
        try:
            fixture.setUp()
            yield fixture
        finally:
            fixture.doCleanups()

    def test_missing_source_proof_still_allows_owned_return_and_confirmed_readback(self):
        self.start_trial()
        self.proof["zone_c_pump"] = "off"
        self.observe(47*60, None)
        self.assertEqual(len(self.actions), 1)
        self.proof["zone_c_pump"] = "on"
        self.observe(48*60, None)
        step, restore = self.actions
        self.assertEqual((restore["before"], restore["target"], restore["owner"]),
                         (225, 230, step["id"]))
        self.assertEqual(self.house.data["phase"], "returning")
        self.apply_command()
        self.observe(49*60, None)
        self.assertEqual(self.house.data["reason"], "repli_circuit_confirme")
        self.assertEqual(self.house.data["circuit_c"]["day"]["value"], 23.)
        self.assertEqual(len(self.actions), 2)

    def test_missing_source_proof_and_loss_of_owner_at_final_read_preserve_manual_choice(self):
        self.start_trial()

        def manual():
            latest = deepcopy(self.rows)
            latest[h.PROOF]["attributes"]["zone_c_owners"] = {}
            return latest

        reread = Mock(side_effect=manual)
        self.observe(47*60, None, reread=reread)
        reread.assert_called_once_with()
        self.assertEqual(self.house.data["phase"], "attention")
        self.assertEqual([cmd["target"] for cmd in self.actions], [225])
