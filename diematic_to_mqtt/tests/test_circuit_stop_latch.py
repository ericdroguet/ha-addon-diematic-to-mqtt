import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from circuit_c_commands import CircuitCommands
from test_circuit_c_commands import Bus


class PersistentStopTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "trial.json"
        self.bus = Bus()
        self.worker = CircuitCommands(self.path)
        self.now = time.time()

    def enqueue(self, operation, char, gate=None, **params):
        data = dict(id=char*32, gate=gate or self.worker.gate, expires=self.now+60,
                    operation=operation, before=230, **params)
        self.worker.enqueue(json.dumps(data).encode(), False, self.now)

    def run_window(self):
        return self.worker.apply(self.bus, 10, self.now)

    def test_pending_cancel_survives_restart_and_explicit_rearm(self):
        old_gate = self.worker.gate
        self.enqueue("trial", "1", regime="day", target=225, owner=None, return_by=self.now+500)
        self.enqueue("stop", "2")
        self.worker = CircuitCommands(self.path)  # before the next Modbus slot
        self.assertTrue(self.worker.stopped)
        stop = self.worker.evidence(self.bus.registers)[1]
        guard = stop["trial_guard"]
        self.assertEqual((guard["state"], guard["gate"], guard["stop_id"], guard["id"]),
                         ("cancelled", old_gate, "2"*32, "1"*32))
        self.assertEqual(stop["restoration"], "no_owned_write")
        self.enqueue("rearm", "3", gate=old_gate)
        self.assertFalse(self.run_window())
        gate = self.worker.gate
        self.bus.registers[35] = 215
        self.enqueue("rearm", "4")
        self.assertFalse(self.run_window())
        self.assertTrue(self.worker.stopped)
        self.bus.registers[35] = 230
        self.enqueue("rearm", "5")
        self.assertTrue(self.run_window())
        self.assertNotEqual(gate, self.worker.gate)
        self.worker = CircuitCommands(self.path)
        self.assertFalse(self.worker.stopped)
        self.enqueue("trial", "6", regime="day", target=225, owner=None, return_by=self.now+500)
        self.assertFalse(self.run_window())
        self.assertEqual(self.worker.evidence(self.bus.registers)[1]["trial_guard"], guard)
        self.assertEqual(self.bus.writes, [])

    def test_stop_in_restored_trial_receipt_fences_restart_if_primary_latch_save_failed(self):
        self.enqueue("trial", "1", regime="day", target=225, owner=None, return_by=self.now+500)
        self.assertTrue(self.run_window())
        with patch.object(self.worker.stop_latch, "save", return_value=False):
            self.enqueue("stop", "2")
        self.assertTrue(self.run_window())
        self.assertEqual(self.bus.writes, [(35, 225), (35, 230)])
        self.assertFalse(self.worker.stop_latch.path.exists())
        self.worker = CircuitCommands(self.path)
        self.assertTrue(self.worker.stopped)
        self.assertEqual(self.worker.status["id"], "2"*32)
        self.enqueue("rearm", "3")
        self.assertTrue(self.run_window())
        self.worker = CircuitCommands(self.path)
        self.assertFalse(self.worker.stopped)
        self.assertEqual(self.worker.trial.state, "restored_history")
        self.assertEqual(self.bus.writes, [(35, 225), (35, 230)])

    def test_stop_without_trial_stays_stopped_across_processes(self):
        self.enqueue("stop", "1")
        self.assertTrue(self.run_window())
        self.worker = CircuitCommands(self.path)
        self.enqueue("step", "2", regime="day", target=225, owner=None)
        self.assertFalse(self.run_window())
        self.assertTrue(self.worker.stopped)
        self.assertEqual(self.bus.writes, [])

    def test_scoped_stop_with_wrong_deadline_cannot_interrupt_matching_id_and_gate(self):
        deadline = self.now + 600
        self.enqueue("trial", "1", regime="day", target=225, owner=None, return_by=deadline)
        self.assertTrue(self.run_window())
        gate = self.worker.gate
        self.enqueue("trial_stop", "2", trial_id="1"*32, trial_gate=gate, return_by=deadline+1)
        self.assertFalse(self.run_window())
        self.assertFalse(self.worker.stopped)
        self.assertEqual(self.worker.owner, ("1"*32, 225))
        self.assertEqual(self.worker.gate, gate)
        self.assertEqual(self.bus.writes, [(35, 225)])

    def test_scoped_stop_before_outward_delivery_fences_late_outward_packet(self):
        gate = self.worker.gate
        deadline = self.now + 600
        self.enqueue("trial_stop", "2", trial_id="1"*32, trial_gate=gate, return_by=deadline)
        self.assertTrue(self.run_window())
        self.enqueue("trial", "1", gate=gate, regime="day", target=225, owner=None, return_by=deadline)
        self.assertFalse(self.run_window())
        self.assertTrue(self.worker.stopped)
        self.assertEqual(self.worker.evidence(self.bus.registers)[1]["trial_guard"]["id"], "1"*32)
        self.assertEqual(self.bus.writes, [])

    def test_unreadable_stop_marker_cannot_be_cleared_by_rearm(self):
        marker = self.worker.stop_latch.path
        marker.write_bytes(b"partial")
        self.worker = CircuitCommands(self.path)
        self.assertTrue(self.worker.stopped)
        self.enqueue("rearm", "1")
        self.assertFalse(self.run_window())
        self.assertEqual(marker.read_bytes(), b"partial")
        self.assertFalse(self.worker.evidence(self.bus.registers)[1]["stop_durable"])

    def test_failure_to_save_stop_is_visible_and_inhibits_process(self):
        with patch("circuit_c_stop.os.replace", side_effect=OSError):
            self.enqueue("stop", "1")
        self.assertTrue(self.worker.stopped)
        self.assertFalse(self.worker.evidence(self.bus.registers)[1]["stop_durable"])
        self.run_window()
        self.enqueue("step", "2", regime="day", target=225, owner=None)
        self.assertFalse(self.run_window())
        self.assertEqual(self.bus.writes, [])
