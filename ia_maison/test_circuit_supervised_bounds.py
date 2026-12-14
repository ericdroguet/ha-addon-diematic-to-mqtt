"""Admission boundaries for the single supervised step. Only simulated adapters are called."""
from copy import deepcopy
from dataclasses import replace
from functools import partial
import unittest
from unittest.mock import Mock, patch

import house_control as h
from test_circuit_c import CircuitFixture


class SupervisedBoundsTest(CircuitFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.sources = {h.SALON:h.SALON_PROBE}
        self.proof["zone_c_bridge"].update(trial_guard_version=2,trial_guard={"state":"idle"})
        self.rows[h.SALON_PROBE]["attributes"].update(device_class="temperature",unit_of_measurement="°C")
        self.auto_probe = False
        self.rows[h.SALON_PROBE]["state"] = "21.5"
        self.other = next(e for e in h.DANFOSS if e!=h.SALON)
        self.backend.write = Mock(return_value=None)
        self.backend.write_circuit = Mock()
        self.select("disarmed")
        self.tick(0)
        self.select("armed")

    def select(self,mode,*,sources=True):
        self.restart(circuit_c_supervised_trial=mode,circuit_c_ambient_sources=self.sources if sources else {})

    def run_ticks(self,start=1,end=76):
        for minute in range(start,end):
            self.tick(minute)

    def assert_no_writes(self):
        self.backend.write.assert_not_called()
        self.backend.write_circuit.assert_not_called()

    def test_rearmed_register_at_23_5_cannot_be_used_as_starting_value(self):
        # The regular adaptive controller could explore a half-degree below this
        # configured fallback. The dedicated operation must still start at 23.
        self.config=replace(self.config,fallback_day=23.5)
        self.proof["zone_c_day"]=23.5
        self.rows[h.DAY]["state"]="23.5"
        self.select("armed")
        self.run_ticks()
        self.assert_no_writes()

    def test_warm_head_cannot_compensate_cold_ambient_or_another_cold_room(self):
        self.rows[h.SALON]["attributes"]["current_temperature"]=23.
        self.rows[h.SALON_PROBE]["state"]="21.1"
        self.run_ticks()
        self.assert_no_writes()
        self.rows[h.SALON_PROBE]["state"]="21.5"
        self.rows[self.other]["attributes"].update(current_temperature=20.,hvac_action="heating")
        self.run_ticks(76,152)
        self.assert_no_writes()

    def test_missing_other_room_cannot_be_hidden_by_remaining_coverage(self):
        self.rows.pop(self.other)
        self.run_ticks()
        self.assert_no_writes()

    def test_no_regular_room_or_circuit_write_when_ambient_source_unconfigured(self):
        self.select("armed",sources=False)
        self.rows[self.other]["attributes"].update(current_temperature=19.,hvac_action="heating")
        self.run_ticks()
        self.assert_no_writes()

    def test_final_read_of_a_different_gate_or_missing_capability_vetoes_start(self):
        reads=[]
        def reread():
            fresh=deepcopy(self.rows)
            channel=fresh[h.PROOF]["attributes"]["zone_c_bridge"]
            if len(reads)%2:
                channel["gate"]="b"*32
            else:
                channel.pop("trial_guard_version")
            reads.append(channel)
            return fresh
        with patch.object(self.house,"step",partial(self.house.step,reread=reread)):
            self.run_ticks()
        self.assertGreaterEqual(len(reads),2)
        self.assert_no_writes()

    def blocked_final_proof(self,change):
        def reread():
            fresh=deepcopy(self.rows)
            change(fresh[h.PROOF],self.last_tick)
            return fresh
        checked=Mock(side_effect=reread)
        with patch.object(self.house,"step",partial(self.house.step,reread=checked)):
            self.run_ticks()
        self.assertTrue(checked.called)
        self.assert_no_writes()

    def test_protocol_one_cannot_start_a_trial_even_if_all_other_guards_pass(self):
        self.proof["zone_c_bridge"]["trial_guard_version"] = 1
        self.run_ticks()
        self.assert_no_writes()

    def test_downgrade_to_protocol_one_on_last_read_cannot_start_a_trial(self):
        self.blocked_final_proof(lambda row, _: row["attributes"]["zone_c_bridge"].update(trial_guard_version=1))

    def test_protocol_one_receipt_cannot_close_dispatched_trial(self):
        self.run_ticks(end=54)
        self.backend.write_circuit.assert_called_once()
        _, trial = self.backend.write_circuit.call_args.args
        self.proof.update(zone_c_day=23., zone_c_owners={})
        self.proof["zone_c_bridge"].update(trial_guard_version=1, trial_guard={
            "state":"restored","value":230,"id":trial["id"],"gate":trial["gate"],
            "source":"bridge_deadline","return_id":"d"*32,"return_by":trial["return_by"]})
        self.tick(int((trial["return_by"]-self.origin)/60)+1)
        self.assertNotIn(self.house.data["supervised_circuit_trial"]["state"], ("restored", "restored_history"))
        self.backend.write_circuit.assert_called_once()

    def test_restored_bridge_heartbeat_on_final_read_cannot_authorize_a_step(self):
        self.blocked_final_proof(lambda row,_:row["attributes"].update(restored=True))

    def test_future_bridge_heartbeat_on_final_read_cannot_authorize_a_step(self):
        def change(row,now):
            row["attributes"]["read_at"]=now+2
            row["state"]=str(now+2)
        self.blocked_final_proof(change)

    def test_other_bridge_trial_on_final_read_cannot_consume_a_new_authorization(self):
        def change(row,now):
            channel=row["attributes"]["zone_c_bridge"]
            channel["trial_guard"]={"state":"active","id":"e"*32,"gate":channel["gate"],"return_by":now+600}
        self.blocked_final_proof(change)

    def test_restored_heartbeat_cannot_close_a_physical_return_until_live_readback(self):
        self.run_ticks(end=54)
        self.backend.write_circuit.assert_called_once()
        _,trial=self.backend.write_circuit.call_args.args
        minute=int((trial["return_by"]-self.origin)/60)+1
        self.proof.update(restored=True,zone_c_day=23.,zone_c_owners={})
        self.proof["zone_c_bridge"]["trial_guard"]={"state":"restored","value":230,"id":trial["id"],
            "gate":trial["gate"],"source":"bridge_deadline","return_id":"d"*32,"return_by":trial["return_by"]}
        self.tick(minute)
        self.assertNotEqual(self.house.data["supervised_circuit_trial"]["state"],"restored")
        self.proof.pop("restored")
        self.tick(minute+1)
        self.assertEqual(self.house.data["supervised_circuit_trial"]["state"],"restored")
        self.backend.write_circuit.assert_called_once()

    def check_persisted_state(self,state,mode,*,local_available):
        # app.main maps the explicit disabled option to None at this boundary.
        self.tick(1)
        permit = {**self.house.data["supervised_circuit_trial"],"state":state}
        if state in ("restored","uncertain"):
            permit.update(id="c"*32,gate=self.proof["zone_c_bridge"]["gate"],started_at=self.origin-600,
                          deadline=self.origin-60)
        if state=="restored":
            permit.update(return_id="d"*32,returned_at=self.origin-60)
        self.house.store(supervised_circuit_trial=permit)
        self.select(mode)
        # Enough warm reports for a new C reduction if the circuit latch were lost.
        self.run_ticks(2,77)
        self.assert_no_writes()
        self.rows[self.other]["attributes"].update(current_temperature=19.,hvac_action="heating")
        self.run_ticks(77,98)
        self.backend.write_circuit.assert_not_called()
        if local_available:
            self.backend.write.assert_called_once()
            self.assertEqual(self.backend.write.call_args.args[0],self.other)
        else:
            self.backend.write.assert_not_called()

    def test_disabled_after_restored_returns_local_authority_only(self):
        self.check_persisted_state("restored",None,local_available=True)

    def test_disabled_after_cancelled_returns_local_authority_only(self):
        self.check_persisted_state("cancelled",None,local_available=True)

    def test_disabled_after_expired_returns_local_authority_only(self):
        self.check_persisted_state("expired",None,local_available=True)

    def test_disabled_with_uncertain_trial_still_blocks_local_orders(self):
        self.check_persisted_state("uncertain",None,local_available=False)

    def test_explicit_disarm_continues_blocking_local_orders_after_restore(self):
        self.check_persisted_state("restored","disarmed",local_available=False)

    def test_no_heating_only_cycles_waits_for_usual_three_hour_reference(self):
        self.cycle_context="mixed"
        self.run_ticks(1,180)
        self.assert_no_writes()
        self.run_ticks(180,197)
        self.backend.write.assert_not_called()
        self.backend.write_circuit.assert_called_once()
        _,payload=self.backend.write_circuit.call_args.args
        self.assertEqual((payload["operation"],payload["before"],payload["target"]),("trial",230,225))
        self.assertGreater(payload["return_by"],self.origin+180*60)
