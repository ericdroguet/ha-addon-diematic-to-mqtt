"""Master-window contract of the legacy bridge and the one-shot supervised trial."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from circuit_c_commands import CircuitCommands
from test_circuit_c_commands import Bus


class TrialBridgeContract(unittest.TestCase):
    def setUp(self):
        self.now = 2_000_000_000.
        self.monotonic = 1000.
        self.enterContext(patch("circuit_c_commands.time.time", side_effect=lambda: self.now))
        self.enterContext(patch("circuit_c_trial.time.monotonic", side_effect=lambda: self.monotonic))
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "trial.json"
        self.bus = Bus()
        self.bridge = CircuitCommands(trial_path=self.path)
        self.gate = self.bridge.gate
        self.end = self.now + 5400

    def queue(self, operation="trial", **values):
        args = {"regime": "day", "id": "1"*32, "gate": self.bridge.gate, "owner": None,
                "expires": self.now+90, "before": 230, "target": 225, "operation": operation}
        if operation == "trial":
            args["return_by"] = self.end
        args.update(values)
        self.bridge.enqueue(json.dumps(args).encode(), False, self.now)

    def master_window(self):
        return self.bridge.apply(self.bus, 10, self.now)

    def tick(self, seconds):
        self.now += seconds
        self.monotonic += seconds
        return self.master_window()

    def status(self):
        return self.bridge.evidence(self.bus.registers)[1]["trial_guard"]

    def start(self):
        self.queue()
        self.assertTrue(self.master_window())
        self.assertEqual(self.status()["state"], "active")
        self.assertEqual(self.bus.writes, [(35, 225)])

    def test_legacy_request_ttl_does_not_restore_and_restart_loses_owner(self):
        self.bridge = CircuitCommands()
        self.queue(operation="step")
        self.assertTrue(self.master_window())
        self.assertFalse(self.tick(5500))
        self.assertEqual(self.bus.registers[35], 225)
        self.bridge = CircuitCommands()
        self.queue(operation="stop", id="2"*32)
        self.assertTrue(self.master_window())
        owners, state = self.bridge.evidence(self.bus.registers)
        self.assertEqual((owners, state["restoration"]), ({}, "no_owned_write"))
        self.assertNotIn("trial_guard_version", state)
        self.assertEqual(self.bus.writes, [(35, 225)])

    def test_new_operation_requires_exact_pair_and_durable_reserved_marker(self):
        for changes in ({"return_by": self.end+1}, {"before": 225, "target": 230},
                        {"owner": "3"*32}, {"return_by": self.now}, {"gate": "0"*32}):
            self.queue(**changes)
            self.assertFalse(self.master_window())
        self.bridge = CircuitCommands(trial_path=self.path / "missing" / "trial")
        self.queue()
        self.assertFalse(self.master_window())
        self.assertEqual(self.status()["reason"], "journal_unavailable")
        self.assertEqual(self.bus.writes, [])

    def test_without_another_message_deadline_causes_one_confirmed_return_and_consumes_trial(self):
        self.start()
        self.assertEqual(json.loads(self.path.read_text())["id"], "1"*32)
        self.assertFalse(self.tick(5399))
        self.assertTrue(self.tick(1))
        receipt = self.status()
        self.assertEqual((receipt["state"], receipt["source"], receipt["id"], receipt["gate"],
                          receipt["value"], receipt["return_by"]),
                         ("restored", "bridge_deadline", "1"*32, self.gate, 230, self.end))
        self.assertNotEqual(receipt["return_id"], receipt["id"])
        self.assertEqual(self.bridge.evidence(self.bus.registers)[0], {})
        self.queue(id="9"*32, return_by=self.now+500)
        self.assertFalse(self.tick(1))
        self.assertEqual(self.bus.writes, [(35, 225), (35, 230)])

    def test_ecs_priority_past_deadline_delays_return_without_discarding_it(self):
        self.start()
        self.bus.registers[427] = 32
        self.assertFalse(self.tick(5400))
        self.assertFalse(self.tick(700))
        self.assertEqual(self.status()["state"], "return_pending")
        self.assertEqual(self.bus.writes, [(35, 225)])
        self.bus.registers[427] = 0
        self.assertTrue(self.tick(1))
        self.assertEqual(self.status()["state"], "restored")
        self.assertEqual(self.bus.registers[35], 230)

    def test_backward_wall_clock_cannot_extend_lease(self):
        self.start()
        self.now -= 111
        self.assertTrue(self.tick(5400))
        self.assertLess(self.now, self.end)
        self.assertEqual(self.status()["source"], "bridge_deadline")

    def test_manual_write_and_reboot_each_abandon_without_reacquiring_on_numeric_match(self):
        for kind in ("manual_same", "manual_changed", "restart"):
            with self.subTest(kind=kind):
                self.path = self.path.with_name(kind)
                self.bus = Bus()
                self.bridge = CircuitCommands(trial_path=self.path)
                self.end = self.now + 5400
                self.start()
                if kind == "manual_same":
                    self.bridge.forget("day")
                elif kind == "manual_changed":
                    self.bus.registers[35] = 220
                    self.bridge.evidence(self.bus.registers, acquired_at=self.now+.01)
                    self.bus.registers[35] = 225
                else:
                    self.bridge = CircuitCommands(trial_path=self.path)
                self.assertEqual(self.status()["state"], "unverified")
                self.assertEqual(self.bridge.evidence(self.bus.registers)[0], {})
                self.assertFalse(self.tick(5400))
                self.queue(id="3"*32, return_by=self.now+600)
                self.assertFalse(self.master_window())
                self.assertEqual(self.bus.writes, [(35, 225)])

    def test_lost_ack_after_applied_return_does_not_repeat_or_confirm(self):
        self.start()
        def ambiguous(panel, addr, data):
            self.bus.writes.append((addr, data[0]))
            self.bus.registers[addr] = data[0]
            raise TimeoutError
        with patch.object(self.bus, "masterWriteAnalog", side_effect=ambiguous):
            self.assertTrue(self.tick(5400))
        self.assertEqual(self.status()["state"], "unverified")
        self.assertFalse(self.tick(600))
        self.assertEqual(self.bus.writes, [(35, 225), (35, 230)])
        self.assertEqual(self.bus.registers[35], 230)

    def test_retries_only_readback_after_ack_and_preserves_manual_setting(self):
        self.start()
        original_read = self.bus.masterReadAnalog
        def missing_readback(panel, addr, count, timeout):
            if count == 1 and addr == 35:
                return {}
            return original_read(panel, addr, count, timeout)
        with patch.object(self.bus, "masterReadAnalog", side_effect=missing_readback):
            self.assertTrue(self.tick(5400))
            self.assertEqual(self.status()["state"], "awaiting_return")
            self.assertFalse(self.tick(5))
        self.bus.registers[35] = 220
        self.assertTrue(self.tick(1))
        self.assertEqual(self.status()["state"], "unverified")
        self.assertEqual((self.bus.registers[35], self.bus.writes), (220, [(35, 225), (35, 230)]))

    def test_stop_fences_old_gate_and_uses_return_receipt_after_reread(self):
        self.start()
        self.queue(operation="stop", id="2"*32)
        self.assertTrue(self.tick(1))
        self.assertNotEqual(self.bridge.gate, self.gate)
        owners, state = self.bridge.evidence(self.bus.registers)
        self.assertEqual((owners, state["state"], state["restoration"]), ({}, "stopped", "confirmed"))
        self.assertEqual((self.status()["source"], self.status()["return_id"]), ("operator_stop", "2"*32))

    def test_stale_full_scan_neither_revokes_an_owner_nor_publishes_old_return(self):
        self.start()
        stale = {**self.bus.registers, 35:230}
        self.assertIsNone(self.bridge.evidence(stale, acquired_at=self.now-.01))
        self.assertEqual(self.bridge.evidence(self.bus.registers, acquired_at=self.now+.01)[0], {"day": "1"*32})
        self.tick(5400)
        self.assertIsNone(self.bridge.evidence({35:225}, acquired_at=self.now-.01))
        self.assertEqual(self.bridge.evidence(self.bus.registers, acquired_at=self.now+.01)[1]
                         ["trial_guard"]["state"], "restored")

    def test_reboot_after_proved_return_recovers_only_historical_receipt(self):
        self.start()
        self.tick(5400)
        last = self.status()
        self.assertEqual((last["state"], last["confirmed_at"]), ("restored", self.now))
        self.bus.registers[35] = 215
        historical = self.bridge.evidence(self.bus.registers, acquired_at=self.now+1)[1]["trial_guard"]
        self.assertEqual(historical["state"], "restored_history")
        self.bridge = CircuitCommands(trial_path=self.path)
        owners, heartbeat = self.bridge.evidence(self.bus.registers, acquired_at=self.now+2)
        receipt = heartbeat["trial_guard"]
        self.assertEqual((owners, receipt["state"], receipt["historical"]), ({}, "restored_history", True))
        for key in ("id", "gate", "return_by", "return_id", "source", "confirmed_at", "value"):
            self.assertEqual(receipt[key], last[key])
        self.assertNotEqual(heartbeat["gate"], receipt["gate"])
        self.queue(id="9"*32, return_by=self.now+800)
        self.assertFalse(self.master_window())
        self.assertEqual(self.bus.registers[35], 215)
        self.assertEqual(self.bus.writes, [(35, 225), (35, 230)])

    def test_failed_save_after_physical_return_remains_unverified_through_restart(self):
        self.start()
        with patch("circuit_c_trial.os.replace", side_effect=OSError):
            self.tick(5400)
        self.assertEqual(self.status()["reason"], "receipt_journal_unavailable")
        self.bridge = CircuitCommands(trial_path=self.path)
        self.assertEqual(self.status()["state"], "unverified")
        self.assertEqual(self.bus.writes, [(35, 225), (35, 230)])

    def test_worker_scan_drops_ownership_even_without_mqtt_publication(self):
        self.start()
        self.bridge.observe_complete_scan({35: 230, 38: 4}, self.now-1)
        self.assertEqual(self.status()["state"], "active")
        self.bus.registers[35] = 215
        self.bridge.observe_complete_scan(self.bus.registers, self.now+1)
        self.bus.registers[35] = 225
        self.assertFalse(self.tick(5400))
        self.assertEqual(self.status()["reason"], "register_changed")
        self.assertEqual(self.bus.writes, [(35, 225)])
