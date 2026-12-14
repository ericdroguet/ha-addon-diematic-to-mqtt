"""Loss of circuit trial attribution and STOP at each physical return boundary."""

import json
import logging
import queue
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_supervised_trial_bridge_contract as contract
from circuit_c_commands import CircuitCommands
from Diematic3Panel import Diematic3Panel
from Diematic32MQTT import read_confirmation

class TrialOwnershipTest(unittest.TestCase):
    def setUp(self):
        self.rig = contract.TrialBridgeContract()
        self.rig.setUp()
        self.addCleanup(self.rig.doCleanups)

    def stall_readback(self, returning):
        r = self.rig
        read = r.bus.masterReadAnalog
        def delayed(panel, addr, count, timeout):
            return None if (addr, count) == (35, 1) else read(panel, addr, count, timeout)
        if returning:
            r.start()
        with patch.object(r.bus, "masterReadAnalog", side_effect=delayed):
            if returning:
                r.tick(5400)
            else:
                r.queue()
                r.master_window()
        self.assertEqual(r.status()["state"], "awaiting_return" if returning else "awaiting_start")

    def assert_loss(self, reason, expected_writes):
        r = self.rig
        self.assertEqual((r.status()["state"], r.status()["reason"]), ("unverified", reason))
        for restart in (False, True):
            if restart:
                r.bridge = CircuitCommands(trial_path=r.path)
            for value in (225, 230):
                r.bus.registers[35] = value
                r.bridge.observe_native_read(r.bus.registers)
                r.tick(1)
            self.assertEqual((r.status()["state"], r.status()["reason"]), ("unverified", reason))
            self.assertEqual(r.bridge.evidence(r.bus.registers)[0], {})
            self.assertEqual(r.bus.writes, expected_writes)

    def test_distinct_scan_during_outward_readback_survives_register_reappearance_and_restart(self):
        self.stall_readback(False)
        self.rig.bridge.observe_complete_scan({35: 215}, self.rig.now + 1)
        self.assert_loss("register_changed", [(35, 225)])

    def test_distinct_scan_during_return_readback_cannot_become_a_receipt(self):
        self.stall_readback(True)
        self.rig.bridge.observe_complete_scan({35: 215}, self.rig.now + 1)
        self.assert_loss("register_changed", [(35, 225), (35, 230)])

    def test_partial_native_block_with_missing_pumps_retires_ownership(self):
        r = self.rig
        r.start()
        read = r.bus.masterReadAnalog
        def partial(panel, addr, count, timeout):
            if addr == 427:
                raise TimeoutError
            return read(panel, addr, count, timeout)
        r.bus.registers[35] = 215
        with patch.object(r.bus, "masterReadAnalog", side_effect=partial):
            r.tick(5400)
        self.assert_loss("register_changed", [(35, 225)])

    def test_final_native_mode_read_captures_change_during_pump_read(self):
        r = self.rig
        r.start()
        read = r.bus.masterReadAnalog
        def changes_mode(panel, addr, count, timeout):
            values = read(panel, addr, count, timeout)
            if addr == 427:
                r.bus.registers[38] = 8
            return values
        with patch.object(r.bus, "masterReadAnalog", side_effect=changes_mode):
            r.tick(5400)
        r.bus.registers[38] = 4
        self.assert_loss("native_regime_changed", [(35, 225)])

    def test_invalid_word_waits_without_writing_or_claiming_a_manual_change(self):
        r = self.rig
        r.start()
        r.bus.registers[35] = 65535
        r.bridge.observe_native_read(r.bus.registers)
        self.assertEqual(r.status()["state"], "active")
        r.tick(5400)
        self.assertEqual(r.status()["state"], "return_pending")
        self.assertEqual(r.bus.writes, [(35, 225)])
        r.bus.registers[35] = 225
        r.tick(1)
        self.assertEqual(r.status()["state"], "restored")

    def test_invalid_direct_readback_does_not_claim_success_or_loss(self):
        self.stall_readback(True)
        r = self.rig
        r.bus.registers[35] = 65535
        r.tick(2)
        self.assertEqual(r.status()["state"], "awaiting_return")
        r.bus.registers[35] = 230
        r.tick(1)
        self.assertEqual(r.status()["state"], "restored")
        self.assertEqual(r.bus.writes, [(35, 225), (35, 230)])

    def test_partial_refresh_preserves_last_complete_snapshot_but_retires_an_observed_divergence(self):
        r = self.rig
        r.start()
        panel = Diematic3Panel.__new__(Diematic3Panel)
        panel.availability = panel.verified_circuit_c = True
        panel.zoneCPump = True
        panel.registers = {35: 225, 38: 4}
        panel.circuit_commands = r.bridge
        panel.regulatorAddress = 10
        panel.last_complete_read_at = r.now + .1
        panel.modBusInterface = SimpleNamespace(masterReadAnalog=lambda _, addr, count: (
            {k: 215 if k == 35 else 4 if k == 38 else 0 for k in range(1, 64)} if addr == 1 else None))
        self.assertFalse(panel.refreshRegisters())
        self.assertEqual(panel.registers[35], 225)
        self.assertEqual(panel.last_complete_read_at, r.now+.1)
        heartbeat = json.loads(read_confirmation(panel, r.now+1, "lab"))
        self.assertNotIn("zone_c_day", heartbeat)
        self.assertNotIn("zone_c_owners", heartbeat)
        self.assert_loss("register_changed", [(35, 225)])

    def test_explicit_same_mode_revokes_but_invalid_selector_does_not(self):
        r = self.rig
        r.start()
        panel = Diematic3Panel.__new__(Diematic3Panel)
        panel.logger = logging.getLogger("test.native.mode")
        panel.verified_circuit_c = True
        panel.circuit_commands = r.bridge
        panel.zoneCModeUpdateRequest = queue.Queue()
        panel.zoneCMode = "invalid"
        self.assertEqual(r.status()["state"], "active")
        panel.zoneCMode = "PERM JOUR"
        self.assertEqual(panel.zoneCModeUpdateRequest.qsize(), 1)
        self.assert_loss("manual_mode_command", [(35, 225)])

    def assert_joined_stop(self):
        r = self.rig
        origin = r.status().copy()
        old_gate = r.bridge.gate
        stop_id = "e"*32
        r.queue(operation="stop", id=stop_id)
        self.assertNotEqual(r.bridge.gate, old_gate)
        self.assertEqual(r.status()["stop_id"], stop_id)
        self.assertEqual(json.loads(r.path.read_text())["stop_id"], stop_id)
        _, status = r.bridge.evidence(r.bus.registers)
        self.assertEqual((status["state"], status["id"]), ("stopping", stop_id))
        r.bus.registers[427] = 0
        r.tick(1)
        receipt = r.status()
        self.assertEqual((receipt["state"], receipt["stop_id"], receipt["source"], receipt["return_id"]),
                         ("restored", stop_id, origin["source"], origin["return_id"]))
        self.assertEqual(r.bridge.evidence(r.bus.registers)[1]["restoration"], "confirmed")
        r.bridge = CircuitCommands(trial_path=r.path)
        self.assertEqual((r.status()["state"], r.status()["stop_id"]), ("restored_history", stop_id))
        self.assertEqual(r.bus.writes, [(35, 225), (35, 230)])

    def test_stop_joins_due_return_and_retains_original_return_id(self):
        r = self.rig
        r.start()
        r.bus.registers[427] = 32
        r.tick(5400)
        self.assertEqual(r.status()["state"], "return_pending")
        self.assert_joined_stop()

    def test_stop_joins_return_already_written_without_a_second_write(self):
        self.stall_readback(True)
        self.assert_joined_stop()

    def test_stop_after_terminal_receipt_is_a_separate_operation(self):
        r = self.rig
        r.start()
        r.tick(5400)
        completed = r.status().copy()
        r.queue(operation="stop", id="d"*32)
        r.tick(1)
        status = r.bridge.evidence(r.bus.registers)[1]
        self.assertEqual((status["state"], status["restoration"]), ("stopped", "no_owned_write"))
        self.assertEqual(r.status()["state"], "restored_history")
        self.assertEqual(r.status()["return_id"], completed["return_id"])
        self.assertNotIn("stop_id", r.status())
        self.assertEqual(r.bus.writes, [(35, 225), (35, 230)])

    def test_older_terminal_receipt_stays_consumed_without_v2_attribution(self):
        r = self.rig
        r.start()
        r.tick(5400)
        old = json.loads(r.path.read_text())
        del old["ownership_version"]
        r.path.write_text(json.dumps(old))
        r.bridge = CircuitCommands(trial_path=r.path)
        self.assertEqual((r.status()["state"], r.status()["reason"]), ("unverified", "pre_v2_receipt"))
        r.queue(id="3"*32, return_by=r.now+300)
        self.assertFalse(r.tick(1))
