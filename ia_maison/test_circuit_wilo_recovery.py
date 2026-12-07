import json
import unittest
from copy import deepcopy
from unittest.mock import patch

import house_control as h
from test_circuit_c import CircuitFixture, advance, iso


class WiloRecoveryTest(CircuitFixture, unittest.TestCase):
    def sample(self, now, *, proof, flow, life_report, counter, reread=None):
        advance(self.rows, now)
        self.deliver_flow(flow, reported_at=now)
        self.rows[h.PROOF]["state"] = str(proof)
        self.proof["read_at"] = proof
        for eid, when in ((h.FLOW, flow), (h.WILO+"compteur_vie_module", life_report)):
            self.rows[eid].update(last_reported=iso(when), last_updated=iso(when))
        self.rows[h.WILO+"compteur_vie_module"]["state"] = str(counter)
        view = self.house.step(self.rows, {}, now, reread=reread, cycles=self.cycles)
        self.assertIsNone(self.house.error)
        return view["decision"]["adaptive_circuit"]["reason"]

    def stop_on_final_read(self):
        for minute in range(45):
            self.tick(minute)
        now = self.origin+45*60

        def reread():
            stopped = deepcopy(self.rows)
            stopped[h.PROOF]["attributes"]["zone_c_pump"] = "off"
            return stopped

        self.sample(now, proof=now, flow=now-40, life_report=now-40, counter=22045, reread=reread)
        self.assertTrue(self.house.wilo_recovery_pending)
        self.assertEqual(self.actions, [])
        return now

    def test_stop_floor_survives_restart_and_ignores_pre_stop_deliveries(self):
        stop = self.stop_on_final_read()
        self.restart()
        for receipt, proof, flow, life, counter in (
            (25, -20, -25, -24, 22046), (50, -10, -15, -12, 22047),
            (60, 60, -15, -12, 22047), (70, 70, 70, -12, 22047),
            (80, 80, 80, 80, 22048), (100, 100, 80, 100, 22049),
        ):
            with self.subTest(receipt=receipt):
                reason = self.sample(stop+receipt, proof=stop+proof, flow=stop+flow,
                                     life_report=stop+life, counter=counter)
                self.assertEqual(reason, "reprise_wilo_en_attente")
        reason = self.sample(stop+120, proof=stop+120, flow=stop+120,
                             life_report=stop+120, counter=22050)
        self.assertEqual(reason, "attente_reference_confort_eau_et_cycles")
        self.assertEqual(self.actions, [])

    def test_legacy_pending_without_date_requires_post_restart_evidence(self):
        stop = self.stop_on_final_read()
        journal = json.loads(self.path.read_text())
        journal.pop("wilo_interrupted_at", None)
        self.path.write_text(json.dumps(journal))
        self.restart()
        for receipt, source, counter in ((60, -20, 22046), (80, -10, 22047), (100, 90, 22048)):
            reason = self.sample(stop+receipt, proof=stop+source, flow=stop+source,
                                 life_report=stop+source, counter=counter)
            self.assertEqual(reason, "reprise_wilo_en_attente")
        self.sample(stop+120, proof=stop+120, flow=stop+120, life_report=stop+120, counter=22049)
        self.assertFalse(self.house.wilo_recovery_pending)
        self.assertEqual(self.actions, [])

    def test_counter_frozen_through_reference_cannot_trigger_a_step_on_first_increment(self):
        # Every HA report is renewed, but the module counter stops advancing.
        for minute in range(35):
            self.tick(minute)
        for minute in range(35, 56):
            now = self.origin+minute*60
            self.sample(now, proof=now, flow=now, life_report=now, counter=22034)
        self.assertEqual(self.actions, [])
        now += 60
        reason = self.sample(now, proof=now, flow=now-119, life_report=now, counter=22035)
        self.assertEqual(self.actions, [])
        self.assertEqual(reason, "reprise_wilo_en_attente")
        self.assertEqual(self.tick(57)["decision"]["adaptive_circuit"]["reason"], "reprise_wilo_en_attente")
        self.assertEqual(self.tick(58)["decision"]["adaptive_circuit"]["reason"], "attente_reference_confort_eau_et_cycles")
        for minute in range(59, 103):
            self.tick(minute)
        self.assertEqual(self.actions, [])
        self.tick(103)
        self.assertEqual([action["target"] for action in self.actions], [225])
        self.apply_command()
        self.tick(104)
        self.assertEqual(self.house.data["phase"], "active")

    def test_observation_gap_is_detected_even_if_first_poll_already_has_new_counter(self):
        self.tick(0)
        self.tick(1)
        now = self.origin+601
        reason = self.sample(now, proof=now, flow=now-119, life_report=now, counter=22200)
        self.assertEqual(reason, "reprise_wilo_en_attente")
        self.assertEqual(self.actions, [])

    def test_ecs_pause_then_counter_reset_and_irregular_fresh_flow_reports(self):
        self.tick(0)
        self.tick(1)
        self.proof["hot_water_pump"] = "on"
        self.tick(2)
        self.proof["hot_water_pump"] = "off"
        stop = self.origin+120
        # The module restarted. The first ON and reset are not a circulation proof.
        # The flow's numeric value stays constant throughout the replay.
        for receipt,flow,life,counter in (
            (20, -10,-10,0), (40,40,40,1), (70,40,40,1), (90,40,88,2),
        ):
            reason = self.sample(stop+receipt, proof=stop+receipt, flow=stop+flow,
                                 life_report=stop+life, counter=counter)
            self.assertEqual(reason, "reprise_wilo_en_attente")
        reason = self.sample(stop+110, proof=stop+110, flow=stop+108,
                             life_report=stop+88, counter=2)
        self.assertEqual(reason, "attente_reference_confort_eau_et_cycles")
        self.assertEqual(self.actions, [])

    def test_counter_report_date_is_required_even_when_the_number_and_flow_advance(self):
        stop = self.stop_on_final_read()
        self.restart()
        for receipt in (25,50):
            reason = self.sample(stop+receipt, proof=stop+receipt, flow=stop+receipt,
                                 life_report=stop-5, counter=23000+receipt)
            self.assertEqual(reason, "reprise_wilo_en_attente")
        self.assertEqual(self.actions, [])

    def test_restored_flow_cannot_count_as_a_new_measurement(self):
        stop = self.stop_on_final_read()
        self.rows[h.FLOW]["attributes"]["restored"] = True
        for receipt in (25,50):
            reason = self.sample(stop+receipt, proof=stop+receipt, flow=stop+receipt,
                                 life_report=stop+receipt, counter=23000+receipt)
            self.assertEqual(reason, "reprise_wilo_en_attente")
        self.assertEqual(self.actions, [])

    def test_pending_recovery_does_not_overwrite_a_manual_change_before_return(self):
        self.start_trial()
        self.proof["zone_c_pump"] = "off"
        self.tick(47)
        self.proof["zone_c_pump"] = "on"
        self.rows[h.FLOW]["state"] = "unavailable"
        now = self.origin+48*60
        advance(self.rows,now)

        def manual_at_reread():
            latest = deepcopy(self.rows)
            latest[h.DAY]["state"] = "21.5"
            latest[h.PROOF]["attributes"].update(zone_c_day=21.5, zone_c_owners={})
            return latest

        self.house.step(self.rows, {}, now, reread=manual_at_reread, cycles=self.cycles)
        self.assertEqual([order["target"] for order in self.actions], [225])
        self.assertEqual(self.house.data["phase"], "attention")

    def test_disarmed_long_stop_persists_once_and_fences_late_on_after_restart(self):
        self.house.enabled = False
        self.proof["zone_c_pump"] = "off"
        with patch.object(self.house, "store", wraps=self.house.store) as writes:
            for minute in range(50):
                self.tick(minute)
        entries = [call for call in writes.call_args_list if "wilo_interrupted_at" in call.kwargs]
        self.assertEqual(len(entries), 1)
        self.assertEqual(self.house.data["wilo_interrupted_at"], self.origin)
        self.assertEqual(self.house.wilo_interrupted_at, self.origin+49*60)
        self.restart()
        self.proof["zone_c_pump"] = "on"
        resumed = self.origin+50*60
        for delay,source in ((10,-50),(30,-30),(45,20),(65,55)):
            reason=self.sample(resumed+delay, proof=resumed+source, flow=resumed+source,
                               life_report=resumed+source, counter=22100+delay)
            expected="attente_reference_confort_eau_et_cycles" if delay==65 else "reprise_wilo_en_attente"
            self.assertEqual(reason, expected)
        self.assertEqual(self.actions, [])

    def test_unchanged_unreadable_journal_on_observed_stop(self):
        self.path.write_text("invalid")
        self.restart()
        self.proof["zone_c_pump"] = "off"
        self.tick(1)
        self.assertEqual(self.path.read_text(), "invalid")
        self.assertEqual(self.actions, [])
