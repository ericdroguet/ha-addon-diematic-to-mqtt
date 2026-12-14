"""Offline replay of add-on restarts and the independent Diematic worker and register."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "diematic_to_mqtt" / "src"))
sys.path.insert(0, str(ROOT / "ia_maison"))

import circuit_c_commands as bridge
import house_control as h
import test_boost_fixtures as lab
import test_circuit_ambient_main as ambient
from test_supervised_transport import Response


class LabBus:
    def __init__(self):
        self.registers = {35: 230, 36: 230, 37: 150, 38: 4, 427: 0, 428: 32}
        self.writes = []
        self.readable = True
        self.write_ack = True
        self.readback_available = True
        self.now = lab.T

    def masterReadAnalog(self, panel, address, count, timeout):
        if self.readable and (count != 1 or self.readback_available):
            return {i: self.registers[i] for i in range(address, address + count)}
        return None

    def masterWriteAnalog(self, panel, address, data):
        if not self.readable:
            raise AssertionError("No write is possible while the physical bus is disconnected")
        self.writes.append((self.now, address, data[0]))
        self.registers[address] = data[0]
        return self.write_ack


class RestartRig:
    """A fresh app.main per run. The bridge, physical registers and disk survive an IA outage."""

    def __init__(self, testcase):
        self.case = ambient.CircuitAmbientMainTest()
        self.case.setUp()
        testcase.addCleanup(self.case.doCleanups)
        self.trial_path = self.case.root / "bridge_trial.json"
        self.worker = bridge.CircuitCommands(trial_path=self.trial_path)
        self.bus = LabBus()
        self.mqtt = True
        self.telemetry = True
        self.commands = []
        self.offline_messages = []
        self.original_read = self.case.read_states
        self.original_wait = self.case.next_poll
        self.case.read_states = self.read_states
        self.case.next_poll = self.next_poll
        self.case.publish = self.publish

    @property
    def journal(self):
        return json.loads((self.case.root / "house_control.json").read_text())

    def publish(self, request, timeout):
        self.case.assertEqual(request.full_url, h.ROOT + "/services/mqtt/publish")
        envelope = json.loads(request.data)
        self.case.assertEqual((envelope["topic"], envelope["qos"], envelope["retain"]),
                              (ambient.TOPIC, 1, False))
        command = json.loads(envelope["payload"])
        self.case.assertEqual(self.journal["circuit_command"], command["id"])
        self.commands.append((self.case.now, command))
        if self.mqtt:
            with patch.object(bridge.time, "monotonic", return_value=self.case.now - lab.T):
                self.worker.enqueue(envelope["payload"].encode(), False, self.case.now)
        else:
            self.offline_messages.append(envelope["payload"].encode())
        return Response(request.full_url, {})

    def poll_bridge(self, when):
        self.bus.now = when
        with (patch.object(bridge.time, "time", return_value=when),
              patch.object(bridge.time, "monotonic", return_value=when - lab.T)):
            self.worker.apply(self.bus, 10, when)
        if self.bus.readable:
            return self.worker.evidence(self.bus.registers)
        return None

    def read_states(self):
        rows = self.original_read()
        if not self.bus.readable or not self.telemetry:
            return [row for row in rows if row["entity_id"] != h.PROOF]
        owners, status = self.worker.evidence(self.bus.registers)
        value = self.bus.registers[35] / 10
        water = 52 + 3 * (value - 23)
        self.case.proof.update(zone_c_day=value, zone_c_owners=owners, zone_c_bridge=status,
                               zone_c_target_temp=water, zone_c_departure_temp=water)
        self.case.rows[h.DAY]["state"] = str(value)
        return rows

    def next_poll(self, event, delay):
        # The worker runs outside the add-on, and may receive a request after the HA call returned.
        self.poll_bridge(self.case.now)
        self.original_wait(event, delay)

    def run(self, until, mode="armed"):
        options_path = self.case.root / "options.json"
        write = Path.write_text

        def install_options(path, data, *args, **kwargs):
            if path == options_path:
                data = json.dumps({**json.loads(data), "circuit_c_supervised_trial": mode})
            return write(path, data, *args, **kwargs)

        with patch.object(Path, "write_text", install_options):
            self.case.replay("warm", configured=True, minutes=until)

    def jump_to(self, when):
        self.case.now = when
        self.case.minute = int((when - lab.T) / 60)

    def start_trial(self, until=51):
        self.run(until)
        self.case.assertEqual(len(self.commands), 1)
        started, command = self.commands[0]
        self.case.assertEqual((command.get("operation"), command["before"], command["target"]),
                              ("trial", 230, 225))
        self.case.assertEqual(self.bus.writes, [(started, 35, 225)])
        self.case.assertTrue(started < command["return_by"] <= started + 90 * 60)
        return started, command


class SupervisedRestartTests(unittest.TestCase):
    def setUp(self):
        self.rig = RestartRig(self)

    def test_bridge_deadline_without_ai_or_mqtt_then_disarmed_restart(self):
        rig = self.rig
        started, first = rig.start_trial()
        deadline = first["return_by"]
        rig.mqtt = False
        rig.poll_bridge(deadline - 1)
        self.assertEqual(rig.bus.writes, [(started, 35, 225)])
        rig.poll_bridge(deadline)
        rig.poll_bridge(deadline + 1)
        owners, status = rig.worker.evidence(rig.bus.registers)
        receipt = status["trial_guard"]
        self.assertEqual((receipt["state"], receipt["id"], receipt["source"], receipt["value"]),
                         ("restored", first["id"], "bridge_deadline", 230))
        self.assertNotIn("day", owners)
        self.assertEqual(rig.bus.writes, [(started, 35, 225), (deadline, 35, 230)])
        self.assertEqual(len(rig.commands), 1)
        rig.mqtt = True
        rig.jump_to(deadline + 60)
        rig.run(rig.case.minute + 3, "disarmed")
        self.assertEqual(rig.journal["supervised_circuit_trial"]["state"], "restored")
        # Exercise both removal of the special mode and explicit rearming beyond
        # the ordinary cooldown, while day, circulation and comfort are still valid.
        rig.run(rig.case.minute + 55, "disabled")
        rig.run(rig.case.minute + 185, "armed")
        self.assertEqual(len(rig.commands), 1)
        self.assertEqual(len(rig.bus.writes), 2)

    def test_bridge_return_issued_at_deadline_requires_separate_modbus_readback(self):
        rig = self.rig
        started, first = rig.start_trial()
        deadline = first["return_by"]
        rig.bus.readback_available = False
        rig.poll_bridge(deadline)
        # The actual register changed on time, but readback has not been observed.
        self.assertEqual(rig.bus.writes, [(started, 35, 225), (deadline, 35, 230)])
        self.assertEqual(rig.bus.registers[35], 230)
        self.assertNotEqual(rig.worker.evidence(rig.bus.registers)[1]["trial_guard"]["state"], "restored")
        rig.poll_bridge(deadline + 5)
        rig.bus.readback_available = True
        rig.poll_bridge(deadline + 35)
        matched = rig.worker.evidence(rig.bus.registers)[1]["trial_guard"]
        self.assertEqual((matched["id"], matched["source"], matched["state"]),
                         (first["id"], "bridge_deadline", "restored"))
        self.assertEqual(len(rig.bus.writes), 2)

    def assert_ai_waits_for_bridge_readback(self, when, first, source):
        rig = self.rig
        guard = rig.worker.evidence(rig.bus.registers)[1]["trial_guard"]
        self.assertEqual((guard["id"], guard["source"], guard["state"], rig.bus.registers[35]),
                         (first["id"], source, "awaiting_return", 230))
        rig.jump_to(when + 1)
        rig.run(rig.case.minute, "disarmed")
        # HA now shows 23 °C. The bridge has written, but cannot yet confirm an independent read.
        permit = rig.journal["supervised_circuit_trial"]
        self.assertEqual((rig.journal["phase"], permit["state"]), ("returning", "returning"))
        self.assertEqual(len(rig.commands), 1)
        rig.bus.readback_available = True
        rig.poll_bridge(when + 35)
        receipt = rig.worker.evidence(rig.bus.registers)[1]["trial_guard"]
        self.assertEqual((receipt["id"], receipt["source"], receipt["state"], receipt["confirmed_at"]),
                         (first["id"], source, "restored", when + 35))
        # The next observed HA sample follows the bridge readback.
        rig.run(rig.case.minute, "disarmed")
        self.assertEqual((rig.journal["phase"], rig.journal["supervised_circuit_trial"]["state"]),
                         ("idle", "restored"))
        self.assertEqual([w[2] for w in rig.bus.writes], [225, 230])
        self.assertEqual(len(rig.commands), 1)

    def test_ai_poll_during_autonomous_return_waits_for_the_bridge_receipt(self):
        rig = self.rig
        _, first = rig.start_trial(until=52)
        self.assertEqual(rig.journal["supervised_circuit_trial"]["state"], "active")
        when = first["return_by"]
        rig.bus.readback_available = False
        rig.poll_bridge(when)
        self.assert_ai_waits_for_bridge_readback(when, first, "bridge_deadline")

    def test_ai_polls_on_rotated_stop_gate_and_between_return_write_and_readback(self):
        rig = self.rig
        started, first = rig.start_trial(until=52)
        when = started + 120
        command = {"id": "e" * 32, "gate": first["gate"], "operation": "stop", "expires": when + 80}
        rig.worker.enqueue(json.dumps(command).encode(), False, when)
        self.assertNotEqual(rig.worker.gate, first["gate"])
        self.assertEqual(rig.bus.registers[35], 225)
        self.assertEqual(rig.worker.evidence(rig.bus.registers)[1]["state"], "stopping")
        # app.main sees the new gate while the worker still owns 22.5 °C; after
        # that IA observation, the worker writes the restoration in its next window.
        rig.bus.readback_available = False
        rig.jump_to(when)
        rig.run(rig.case.minute, "disarmed")
        self.assertEqual(rig.journal["supervised_circuit_trial"]["state"], "returning")
        self.assert_ai_waits_for_bridge_readback(when, first, "operator_stop")

    def test_lost_return_modbus_ack_stays_uncertain_even_at_correct_register(self):
        rig = self.rig
        _, first = rig.start_trial()
        deadline = first["return_by"]
        rig.bus.write_ack = False
        rig.poll_bridge(deadline)
        self.assertEqual(rig.bus.registers[35], 230)
        self.assertEqual(rig.worker.evidence(rig.bus.registers)[1]["trial_guard"]["state"], "unverified")
        rig.bus.write_ack = True
        rig.jump_to(deadline + 60)
        rig.run(rig.case.minute + 4, "disarmed")
        self.assertNotEqual(rig.journal["supervised_circuit_trial"]["state"], "restored")
        self.assertEqual([w[2] for w in rig.bus.writes], [225, 230])
        self.assertEqual(len(rig.commands), 1)

    def test_unreachable_bus_at_deadline_waits_for_physical_guard(self):
        rig = self.rig
        started, first = rig.start_trial()
        deadline = first["return_by"]
        rig.bus.readable = False
        for when in (deadline, deadline + 60, deadline + 600):
            rig.poll_bridge(when)
        self.assertEqual(rig.bus.writes, [(started, 35, 225)])
        self.assertEqual(rig.bus.registers[35], 225)
        rig.bus.readable = True
        rig.poll_bridge(deadline + 601)
        rig.poll_bridge(deadline + 602)
        owners, state = rig.worker.evidence(rig.bus.registers)
        self.assertEqual(rig.bus.writes, [(started, 35, 225), (deadline + 601, 35, 230)])
        self.assertEqual(state["trial_guard"]["source"], "bridge_deadline")
        self.assertEqual(state["trial_guard"]["state"], "restored")
        self.assertNotIn("day", owners)

    def test_manual_write_at_same_value_during_ai_outage_preserves_manual_control(self):
        rig = self.rig
        started, first = rig.start_trial()
        # This is the supported manual-MQTT hook, even for an unchanged register.
        rig.worker.forget("day")
        rig.bus.registers[35] = 225
        rig.poll_bridge(first["return_by"])
        rig.jump_to(first["return_by"] + 60)
        rig.run(rig.case.minute + 5, "disarmed")
        rig.run(rig.case.minute + 55)
        self.assertEqual(rig.bus.registers[35], 225)
        self.assertEqual(rig.bus.writes, [(started, 35, 225)])
        self.assertEqual(len(rig.commands), 1)
        self.assertNotEqual(rig.journal["supervised_circuit_trial"]["state"], "restored")

    def test_new_bridge_gate_without_ownership_does_not_restore_by_numeric_equality(self):
        rig = self.rig
        started, first = rig.start_trial()
        rig.worker = bridge.CircuitCommands(trial_path=rig.trial_path)
        interrupted = rig.worker.evidence(rig.bus.registers)[1]["trial_guard"]
        self.assertEqual((interrupted["state"], interrupted["reason"]), ("unverified", "bridge_restart"))
        self.assertNotEqual(rig.worker.gate, first["gate"])
        rig.poll_bridge(first["return_by"])
        rig.jump_to(first["return_by"] + 60)
        rig.run(rig.case.minute + 55)
        self.assertEqual(rig.bus.writes, [(started, 35, 225)])
        self.assertEqual(rig.bus.registers[35], 225)
        self.assertEqual(len(rig.commands), 1)
        self.assertNotEqual(rig.journal["supervised_circuit_trial"]["state"], "restored")

    def test_missing_modbus_write_ack_does_not_forge_ownership(self):
        rig = self.rig
        # The register changes but the serial response is lost. Attributing
        # a matching number to the command would overwrite an intervening user.
        rig.bus.write_ack = False
        started, first = rig.start_trial()
        rig.bus.write_ack = True
        rig.poll_bridge(first["return_by"])
        rig.jump_to(first["return_by"] + 60)
        rig.run(rig.case.minute + 5, "disarmed")
        owners, _ = rig.worker.evidence(rig.bus.registers)
        self.assertNotIn("day", owners)
        self.assertEqual(rig.bus.writes, [(started, 35, 225)])
        self.assertEqual(rig.bus.registers[35], 225)
        self.assertEqual(len(rig.commands), 1)
        self.assertNotEqual(rig.journal["supervised_circuit_trial"]["state"], "restored")

    def test_late_evidence_after_missing_ack_restores_owned_register_once(self):
        rig = self.rig
        started, first = rig.start_trial()
        rig.telemetry = False
        rig.run(56, "disarmed")
        self.assertEqual(rig.bus.writes, [(started, 35, 225)])
        self.assertEqual(len(rig.commands), 1)
        rig.telemetry = True
        rig.run(61, "disarmed")
        self.assertEqual([entry[2] for entry in rig.bus.writes], [225, 230])
        self.assertEqual(len(rig.commands), 2)
        returned, command = rig.commands[-1]
        self.assertLess(returned, first["return_by"])
        self.assertEqual((command["before"], command["target"], command["owner"]),
                         (225, 230, first["id"]))
        self.assertEqual(rig.journal["supervised_circuit_trial"]["state"], "restored")
        rig.run(120)
        self.assertEqual(len(rig.commands), 2)
        self.assertEqual(len(rig.bus.writes), 2)

    def test_delayed_return_receipt_survives_restart_without_another_write(self):
        rig = self.rig
        _, first = rig.start_trial()
        while len(rig.commands) == 1 and rig.case.minute < 60:
            rig.run(rig.case.minute, "disarmed")
        self.assertEqual(len(rig.commands), 2)
        _, returned = rig.commands[-1]
        self.assertEqual(returned["owner"], first["id"])
        self.assertEqual([w[2] for w in rig.bus.writes], [225, 230])
        rig.telemetry = False
        rig.run(65, "disarmed")
        self.assertNotEqual(rig.journal["supervised_circuit_trial"]["state"], "restored")
        self.assertEqual(len(rig.commands), 2)
        rig.telemetry = True
        rig.run(70, "disarmed")
        self.assertEqual(rig.journal["supervised_circuit_trial"]["state"], "restored")
        self.assertEqual(len(rig.bus.writes), 2)
        self.assertEqual(len(rig.commands), 2)

    def test_lost_mqtt_return_cannot_execute_after_expiry_or_replay_consumed_trial(self):
        rig = self.rig
        started, first = rig.start_trial()
        rig.mqtt = False
        rig.run(60, "disarmed")
        self.assertEqual(len(rig.offline_messages), 1)
        returned, command = rig.commands[-1]
        self.assertLess(returned, first["return_by"])
        self.assertEqual(command["owner"], first["id"])
        self.assertEqual(rig.bus.writes, [(started, 35, 225)])
        self.assertNotEqual(rig.journal["supervised_circuit_trial"]["state"], "restored")
        rig.mqtt = True
        late = command["expires"] + 1
        rig.worker.enqueue(rig.offline_messages[0], False, late)
        rig.poll_bridge(late)
        self.assertEqual(rig.bus.registers[35], 225)
        rig.poll_bridge(first["return_by"])
        rig.poll_bridge(first["return_by"] + 1)
        rig.jump_to(first["return_by"] + 60)
        rig.run(rig.case.minute + 5, "disarmed")
        self.assertEqual(rig.journal["supervised_circuit_trial"]["state"], "restored")
        rig.run(rig.case.minute + 55, "armed")
        self.assertEqual(len(rig.commands), 2)
        self.assertEqual([x[2] for x in rig.bus.writes], [225, 230])
