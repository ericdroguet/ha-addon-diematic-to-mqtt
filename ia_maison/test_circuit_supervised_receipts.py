"""Reconcile partial and historical bridge receipts without issuing a second command."""
import json
import unittest

import house_control as h
import test_circuit_supervised_bounds as bounds


class SupervisedReceiptsTest(unittest.TestCase):
    def setUp(self):
        self.sim = bounds.SupervisedBoundsTest()
        self.addCleanup(self.sim.doCleanups)
        self.sim.setUp()
        self.sim.run_ticks(end=54)
        self.sim.backend.write_circuit.assert_called_once()
        _, self.start = self.sim.backend.write_circuit.call_args.args
        self.bridge = self.sim.proof["zone_c_bridge"]
        self.guard = {"id": self.start["id"], "gate": self.start["gate"],
                      "return_by": self.start["return_by"], "value": 225, "state": "active"}
        self.bridge["trial_guard"] = self.guard
        self.sim.proof.update(zone_c_day=22.5, zone_c_owners={"day": self.start["id"]})
        self.sim.rows[h.DAY]["state"] = "22.5"
        self.sim.tick(54)
        self.assertEqual(self.permit()["state"], "active")

    def permit(self):
        return json.loads(self.sim.path.read_text())["supervised_circuit_trial"]

    def partly_returned(self, source):
        # The operator may request a stop early; the autonomous deadline is absolute.
        minute = 55 if source == "operator_stop" else int((self.start["return_by"] - self.sim.origin)/60) + 1
        self.guard.update(state="return_pending", return_id="a"*32, source=source)
        if source == "operator_stop":
            self.guard["stop_id"] = self.guard["return_id"]
            self.bridge.update(state="stopping", gate="b"*32, id=self.guard["stop_id"])
        self.sim.proof["zone_c_owners"] = {}
        self.sim.tick(minute)
        self.assertEqual(self.permit()["state"], "returning")
        self.guard.update(state="awaiting_return")
        self.sim.proof["zone_c_day"] = 23.
        self.sim.rows[h.DAY]["state"] = "23."
        self.sim.tick(minute + 1)
        self.assertEqual(self.permit()["state"], "returning")
        self.assertNotIn("returned_at", self.permit())
        self.sim.backend.write_circuit.assert_called_once()
        return minute + 2

    def check_return(self, source):
        minute = self.partly_returned(source)
        self.guard.update(state="restored", value=230, confirmed_at=self.sim.origin + (minute - .5)*60)
        if source == "operator_stop":
            self.bridge.update(state="stopped",restoration="confirmed")
        self.sim.tick(minute)
        self.assertEqual(self.permit()["state"], "restored")
        self.sim.backend.write_circuit.assert_called_once()

    def test_rotated_stop_gate_waits_for_physical_receipt(self):
        self.check_return("operator_stop")

    def test_deadline_return_waits_for_physical_receipt(self):
        self.check_return("bridge_deadline")

    def test_historical_receipt_allows_new_gate_and_preserves_current_register(self):
        minute = self.partly_returned("bridge_deadline")
        confirmed_at = self.sim.origin + (minute - .5)*60
        self.guard.update(state="restored_history", historical=True, value=230, confirmed_at=confirmed_at)
        self.bridge["gate"] = "c"*32
        self.sim.proof["zone_c_day"] = 23.5
        self.sim.rows[h.DAY]["state"] = "23.5"
        self.sim.tick(minute)
        self.assertEqual(self.permit()["state"], "restored_history")
        self.assertEqual(self.permit()["returned_at"], confirmed_at)
        self.assertEqual(self.sim.proof["zone_c_day"], 23.5)
        self.sim.backend.write_circuit.assert_called_once()

    def test_loss_of_entire_snapshot_latches_reason_then_returns_on_live_proof(self):
        self.sim.house.supervised_data_interrupted(self.sim.origin + 54.5*60)
        self.assertEqual(self.permit()["return_reason"], "essai_unique_preuves_perdues")
        self.sim.backend.write_circuit.assert_called_once()
        self.sim.tick(55)
        self.assertEqual(self.sim.backend.write_circuit.call_count, 2)
        _, restore = self.sim.backend.write_circuit.call_args.args
        self.assertEqual((restore["owner"], restore["before"], restore["target"]),
                         (self.start["id"], 225, 230))
        self.assertEqual(self.permit()["state"], "returning")


if __name__ == "__main__":
    unittest.main()
