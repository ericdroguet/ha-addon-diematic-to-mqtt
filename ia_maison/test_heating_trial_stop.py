"""Synthetic operator STOP, concurrent bridge return, and explicit native rearm."""
from copy import deepcopy
from functools import partial
import json
from unittest.mock import patch
import unittest

import heating_dashboard_ui as ui
import heating_journal as journal
import heating_trial_status as trial_status
import house_control as house
import test_circuit_supervised_bounds as bounds
import test_circuit_supervised_receipts as receipts


class HeatingTrialStopTest(unittest.TestCase):
    stop = "d"*32
    rotated = "b"*32

    def active(self):
        rig = receipts.SupervisedReceiptsTest()
        self.addCleanup(rig.doCleanups)
        rig.setUp()
        self.sim = rig.sim
        self.guard = rig.guard
        self.bridge = rig.bridge
        self.permit = rig.permit

    def waiting(self):
        self.sim = bounds.SupervisedBoundsTest()
        self.addCleanup(self.sim.doCleanups)
        self.sim.setUp()
        self.bridge = self.sim.proof["zone_c_bridge"]

    def commands(self):
        return [call.args[1] for call in self.sim.backend.write_circuit.call_args_list]

    def readback(self):
        self.sim.proof.update(zone_c_day=23.,zone_c_owners={})
        self.sim.rows[house.DAY]["state"]="23"

    def dashboard(self):
        raw = trial_status.capture(self.sim.house.reply()["session"],self.sim.rows,self.sim.last_tick,house)
        view = journal.project({"schema_version":1,"events":[{"at":self.sim.last_tick,"supervised_trial":raw}]},
                               mode="local",as_of=self.sim.last_tick)
        return view["supervised_trial"],ui.page(view).decode()

    def test_local_stop_before_dispatch_survives_removal_rearm_and_restart(self):
        self.waiting()
        self.sim.house.stop_c = True
        self.sim.tick(1)
        self.assertEqual(self.commands(),[])
        self.assertEqual(self.sim.house.data["supervised_circuit_trial"]["state"],"cancelled")
        self.bridge.update(state="ready",gate=self.rotated)
        self.sim.select("armed")
        self.sim.run_ticks(2,85)
        self.assertEqual(self.commands(),[])
        self.assertEqual(self.sim.house.data["supervised_circuit_trial"]["operator_stop"],"requested")

    def test_observed_stop_before_dispatch_consumes_permit_without_relying_on_new_gate(self):
        self.waiting()
        self.bridge.update(state="stopped",gate=self.rotated,id=self.stop,restoration="no_owned_write")
        self.sim.tick(1)
        self.bridge.update(state="ready",gate="c"*32)
        self.sim.select("armed")
        self.sim.run_ticks(2,85)
        self.assertEqual(self.commands(),[])
        self.assertEqual(self.sim.house.data["supervised_circuit_trial"]["state"],"cancelled")

    def test_external_stop_only_on_final_admission_read_consumes_the_waiting_permit(self):
        self.waiting()
        calls=[]
        def reread():
            rows=deepcopy(self.sim.rows)
            rows[house.PROOF]["attributes"]["zone_c_bridge"].update(state="stopping",id=self.stop,gate=self.rotated)
            calls.append(True)
            return rows
        with patch.object(self.sim.house,"step",partial(self.sim.house.step,reread=reread)):
            self.sim.run_ticks(1,61)
        self.assertTrue(calls)
        self.sim.select("armed")
        self.sim.run_ticks(61,125)
        self.assertEqual(self.commands(),[])
        self.assertEqual(self.sim.house.data["supervised_circuit_trial"]["state"],"cancelled")

    def test_stop_on_last_return_read_is_not_a_manual_intervention(self):
        self.active()
        self.sim.house.supervised_data_interrupted(self.sim.last_tick)
        def reread():
            rows=deepcopy(self.sim.rows)
            channel=rows[house.PROOF]["attributes"]["zone_c_bridge"]
            channel.update(state="stopping",id=self.stop,gate=self.rotated)
            channel["trial_guard"]["stop_id"]=self.stop
            return rows
        with patch.object(self.sim.house,"step",partial(self.sim.house.step,reread=reread)):
            self.sim.tick(55)
        self.assertNotEqual(self.permit()["state"],"manual")
        self.assertEqual(len(self.commands()),1)
        self.bridge.update(state="stopping",id=self.stop,gate=self.rotated)
        self.guard.update(stop_id=self.stop)
        self.sim.tick(56)
        self.assertEqual(self.permit()["operator_stop"],"accepted")

    def test_local_stop_has_priority_over_due_return_and_is_durable_before_delivery(self):
        self.active()
        self.sim.house.supervised_data_interrupted(self.sim.last_tick)
        self.sim.house.stop_c = True
        def capture(topic,cmd):
            on_disk=json.loads(self.sim.path.read_text())
            self.assertEqual(on_disk["circuit_request"],cmd)
            self.assertEqual(on_disk["supervised_circuit_trial"]["stop_id"],cmd["id"])
        self.sim.backend.write_circuit.side_effect=capture
        self.sim.tick(55)
        stop=self.commands()[-1]
        self.assertEqual(stop["operation"],"trial_stop")
        self.assertEqual((stop["trial_id"],stop["trial_gate"],stop["return_by"]),
                         (self.permit()["id"],self.permit()["gate"],self.permit()["deadline"]))
        self.assertNotIn("target",stop)
        self.sim.select("armed")
        self.sim.tick(56)
        self.assertEqual(len(self.commands()),2)
        self.bridge.update(state="stopping",id=stop["id"],gate=self.rotated)
        self.guard.update(stop_id=stop["id"],state="return_pending",source="operator_stop",return_id=stop["id"])
        self.sim.tick(57)
        self.assertEqual(self.permit()["operator_stop"],"accepted")
        self.assertNotIn("returned_at",self.permit())
        self.readback()
        self.guard.update(state="restored",value=230)
        self.bridge.update(state="stopped",restoration="confirmed")
        self.sim.tick(58)
        self.assertEqual(self.permit()["state"],"restored")
        self.assertEqual(self.permit()["operator_stop"],"confirmed")
        self.assertEqual(self.permit()["return_source"],"operator_stop")
        self.assertEqual(len(self.commands()),2)

    def test_foreign_owner_gets_only_the_original_campaign_stop_even_after_restart(self):
        self.active()
        initial = self.permit()
        self.sim.proof["zone_c_owners"]={"day":"f"*32}
        self.bridge.update(state="ready",gate=self.rotated,trial_guard={"state":"idle"})
        self.sim.restart(stop_c=True,circuit_c_supervised_trial="armed")
        self.sim.tick(55)
        stop=self.commands()[-1]
        self.assertEqual((stop["operation"],stop["trial_id"],stop["trial_gate"],stop["gate"],stop["return_by"]),
                         ("trial_stop",initial["id"],initial["gate"],self.rotated,initial["deadline"]))
        self.bridge.update(stop_durable=True,trial_guard={"state":"cancelled","gate":initial["gate"],
                           "id":initial["id"],"stop_id":stop["id"],"return_by":stop["return_by"]})
        self.sim.tick(56)
        self.assertEqual(self.permit()["state"],"cancelled")
        self.assertNotIn("returned_at",self.permit())
        self.assertEqual(self.sim.proof["zone_c_owners"]["day"],"f"*32)
        self.sim.restart(stop_c=True)
        self.sim.run_ticks(57,73)
        self.assertEqual([c["operation"] for c in self.commands()],["trial","trial_stop"])

    def test_older_bridge_or_unrelated_trial_cannot_acknowledge_scoped_stop(self):
        self.active()
        self.sim.house.stop_c=True
        self.bridge["trial_guard_version"]=1
        self.sim.tick(55)
        self.assertEqual(len(self.commands()),1)
        self.bridge["trial_guard_version"]=2
        self.guard.update(id="f"*32)
        self.sim.tick(56)
        stop=self.commands()[-1]
        self.assertEqual(stop["operation"],"trial_stop")
        self.assertNotEqual(stop["trial_id"],self.guard["id"])
        self.guard.update(state="cancelled",stop_id=stop["id"])
        self.sim.tick(57)
        self.assertEqual(self.permit()["state"],"uncertain")
        self.sim.run_ticks(58,68)
        self.assertEqual([c["operation"] for c in self.commands()],["trial","trial_stop"])

    def joined_stop(self):
        self.active()
        self.sim.house.supervised_data_interrupted(self.sim.last_tick)
        self.sim.tick(55)
        ret=self.commands()[-1]
        self.assertEqual((ret["before"],ret["target"]),(225,230))
        self.guard.update(state="awaiting_return",return_id=ret["id"],source="controller_return",
                          stop_id=self.stop)
        self.bridge.update(state="stopping",gate=self.rotated,id=self.stop)
        self.readback()
        self.sim.tick(56)
        self.assertEqual(self.permit()["state"],"returning")
        self.assertEqual(self.permit()["operator_stop"],"accepted")
        self.assertNotIn("returned_at",self.permit())
        return ret

    def test_stop_after_controller_write_preserves_return_origin_and_readback(self):
        self.joined_stop()
        self.guard.update(state="restored",value=230)
        self.bridge.update(state="stopped",restoration="confirmed")
        self.sim.tick(57)
        self.assertEqual((self.permit()["state"],self.permit()["return_source"]),("restored","controller_return"))
        view,html=self.dashboard()
        self.assertEqual((view["operator_stop"],view["return_source"]),("confirmed","controller_return"))
        self.assertIn("Arrêt opérateur",html)
        self.assertIn("Demande du coordinateur",html)
        self.assertNotIn(self.stop,json.dumps(view))
        self.assertEqual(len(self.commands()),2)

    def test_failed_stop_persistence_is_independent_of_physical_return_and_of_another_stop(self):
        self.joined_stop()
        self.guard.update(state="restored",value=230)
        self.bridge.update(state="stopped",restoration="confirmed",stop_durable=False)
        self.sim.tick(57)
        self.assertEqual((self.permit()["state"],self.permit()["stop_durable"]),("restored",False))
        _,html=self.dashboard()
        self.assertIn("Non confirmée",html)
        self.sim.select("disarmed")
        self.bridge.update(id="e"*32,stop_durable=True)
        self.sim.tick(58)
        self.assertIs(self.permit()["stop_durable"],False)
        view,html=self.dashboard()
        self.assertIs(view["stop_durable"],False)
        self.assertEqual(view["operator_stop"],"confirmed")
        self.assertIn("Non confirmée",html)
        self.bridge["id"]=self.stop
        self.sim.tick(59)
        self.assertIs(self.permit()["stop_durable"],True)

    def test_stop_selected_during_outage_stays_requested_after_it_is_removed(self):
        self.active()
        self.sim.restart(stop_c=True,circuit_c_supervised_trial="armed")
        self.sim.house.observe_trial_permit(self.sim.last_tick)
        self.assertEqual(self.permit()["operator_stop"],"requested")
        self.sim.restart(circuit_c_supervised_trial="armed")
        self.sim.tick(55)
        self.assertEqual([cmd["operation"] for cmd in self.commands()],["trial","trial_stop"])

    def test_other_return_id_cannot_confirm_even_after_matching_stop(self):
        self.joined_stop()
        self.guard.update(state="restored",value=230,return_id="e"*32)
        self.bridge.update(state="stopped",restoration="confirmed")
        self.sim.tick(57)
        self.assertNotIn("returned_at",self.permit())
        self.assertNotEqual(self.permit()["operator_stop"],"confirmed")
        self.assertEqual(len(self.commands()),2)

    def test_unrelated_stop_after_confirmed_return_only_recovers_historical_receipt(self):
        self.active()
        self.sim.house.supervised_data_interrupted(self.sim.last_tick)
        self.sim.tick(55)
        ret=self.commands()[-1]
        self.guard.update(state="restored_history",value=230,historical=True,confirmed_at=self.sim.last_tick+10,
                          return_id=ret["id"],source="controller_return")
        self.bridge.update(state="stopped",id=self.stop,restoration="no_owned_write",gate=self.rotated)
        self.readback()
        self.sim.tick(56)
        self.assertEqual(self.permit()["state"],"restored_history")
        self.assertNotIn("operator_stop",self.permit())
        self.assertEqual(self.permit()["return_source"],"controller_return")

    def test_stop_in_historical_receipt_does_not_overwrite_a_new_manual_value(self):
        self.joined_stop()
        self.guard.update(state="restored_history",historical=True,confirmed_at=self.sim.last_tick+10,value=230)
        self.bridge.update(state="ready",gate="f"*32)
        self.sim.proof["zone_c_day"]=24
        self.sim.rows[house.DAY]["state"]="24"
        self.sim.tick(57)
        self.assertEqual((self.permit()["state"],self.permit()["operator_stop"]),("restored_history","confirmed"))
        self.assertEqual(self.sim.proof["zone_c_day"],24)
        self.assertEqual(len(self.commands()),2)

    def test_explicit_native_rearm_after_consumption_does_not_rearm_trial(self):
        self.waiting()
        self.bridge.update(state="stopped",gate=self.rotated,id=self.stop,restoration="no_owned_write")
        self.sim.tick(1)
        self.sim.restart(rearm_c=self.rotated+":23")
        self.sim.tick(2)
        self.sim.tick(3)
        self.assertEqual([cmd["operation"] for cmd in self.commands()],["rearm"])
        self.bridge.update(state="ready",gate="c"*32,id=self.commands()[0]["id"],value=230)
        self.sim.tick(4)
        self.assertEqual(self.sim.house.data["circuit_operator"]["rearmed_gate"],"c"*32)
        self.sim.select("armed")
        self.sim.run_ticks(5,90)
        self.assertEqual(len(self.commands()),1)
        self.assertEqual(self.sim.house.data["supervised_circuit_trial"]["state"],"cancelled")


if __name__=="__main__":
    unittest.main()
