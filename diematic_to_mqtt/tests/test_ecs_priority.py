import importlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from ecs_priority import EcsPriority


class PriorityTest(unittest.TestCase):
    def setUp(self):
        self.command = EcsPriority()
        self.command.enabled = True
        self.clock = 100
        for function in ("time", "monotonic"):
            p = patch(f"ecs_priority.time.{function}", side_effect=lambda: self.clock)
            p.start()
            self.addCleanup(p.stop)
        self.bus = Mock()
        self.bus.masterReadAnalog.return_value = {60: 1}
        self.bus.masterWriteAnalog.return_value = True

    def test_round_trip_requires_fresh_readback(self):
        self.command.observe(1)
        self.assertTrue(self.command.enqueue(b"0", False))
        self.assertFalse(self.command.enqueue(b"0", False))
        self.assertTrue(self.command.apply(self.bus, 10, self.clock))
        self.bus.masterReadAnalog.assert_called_once_with(10, 60, 1, timeout=.4)
        self.bus.masterWriteAnalog.assert_called_once_with(10, 60, [0])
        self.assertFalse(self.command.ready())
        self.command.observe(0)
        self.assertTrue(self.command.ready())
        self.assertTrue(self.command.enqueue(b"1.0", False))
        self.bus.masterReadAnalog.return_value = {60: 0}
        self.assertTrue(self.command.apply(self.bus, 10, self.clock))
        self.bus.masterWriteAnalog.assert_called_with(10, 60, [1])
        self.command.observe(1)
        self.assertTrue(self.command.ready())

    def test_off_by_default_rejects_bad_codes_retained_and_noop(self):
        self.assertFalse(EcsPriority().enqueue(b"0", False))
        self.command.observe(1)
        for payload, retained in ((b"2", False), (b"-1", False), (b"0.25", False),
                                  (b"0", True), (b"1", False), (b"NaN", False)):
            self.assertFalse(self.command.enqueue(payload, retained))
        self.assertFalse(self.command.apply(self.bus, 10, self.clock))
        self.bus.masterWriteAnalog.assert_not_called()

    def test_manual_edit_or_bad_preflight_is_not_overwritten(self):
        for result in ({60: 0}, {60: 65535}, {60: 2}, {}):
            with self.subTest(result=result):
                self.command.observe(1)
                self.assertTrue(self.command.enqueue(b"0", False))
                self.bus.masterReadAnalog.return_value = result
                self.assertTrue(self.command.apply(self.bus, 10, self.clock))
                self.bus.masterWriteAnalog.assert_not_called()

    def test_stale_data_and_expired_intent(self):
        self.command.observe(1)
        self.clock += 151
        self.assertFalse(self.command.enqueue(b"0", False))
        self.command.observe(1)
        self.assertTrue(self.command.enqueue(b"0", False))
        self.clock += 30
        self.assertFalse(self.command.apply(self.bus, 10, self.clock))
        self.bus.masterReadAnalog.assert_not_called()
        self.bus.masterWriteAnalog.assert_not_called()

    def test_disconnect_clears_queued_command(self):
        self.command.observe(1)
        self.assertTrue(self.command.enqueue(b"0", False))
        self.command.invalidate()
        self.command.observe(1)
        self.assertFalse(self.command.apply(self.bus, 10, self.clock))
        self.bus.masterWriteAnalog.assert_not_called()

    def test_no_retry_after_failed_confirmation(self):
        for write_ack, readback in ((True, 1), (False, 0), (False, None)):
            c = EcsPriority()
            c.enabled = True
            c.observe(1)
            self.assertTrue(c.enqueue(b"0", False))
            self.bus.masterWriteAnalog.return_value = write_ack
            self.assertTrue(c.apply(self.bus, 10, self.clock))
            c.observe(readback)
            self.assertTrue(c.blocked)
            self.assertFalse(c.enqueue(b"1" if readback == 0 else b"0", False))
            self.assertFalse(c.apply(self.bus, 10, self.clock))

    def test_mqtt_entry_point_disallows_retained_and_non_diematic3(self):
        bridge = importlib.import_module("Diematic32MQTT")
        panel = SimpleNamespace(availability=True, ecs_priority=self.command)
        self.command.observe(1)
        msg = SimpleNamespace(topic="test/advanced/60/set", payload=b"0", retain=True)
        with patch.multiple(bridge, create=True, regulatorType="Diematic3", panel=panel,
                            mqttTopicPrefix="test", logger=Mock()):
            bridge.paramSet(None, None, msg)
            self.assertFalse(self.command.apply(self.bus, 10, self.clock))
            msg.retain = False
            bridge.regulatorType = "Diematic4"
            bridge.paramSet(None, None, msg)
            self.assertFalse(self.command.apply(self.bus, 10, self.clock))
            bridge.regulatorType = "Diematic3"
            bridge.paramSet(None, None, msg)
            self.assertTrue(self.command.apply(self.bus, 10, self.clock))
            self.bus.masterWriteAnalog.assert_called_once_with(10, 60, [0])

    def test_ha_discovery_is_opt_in_and_non_optimistic(self):
        import json
        bridge = importlib.import_module("Diematic32MQTT")
        mqtt = Mock()
        hass = bridge.Hassio.Hassio(mqtt, "test", "boiler", "homeassistant")
        hass.availabilityInfo("status", "Online", "Offline")
        hass.setDevice("De Dietrich", "Diematic3", "boiler")
        panel = SimpleNamespace(ecs_priority=self.command, advanced_probe=SimpleNamespace(enabled=False))
        with patch.multiple(bridge, create=True, regulatorType="Diematic3", panel=panel,
                            hassio=hass, logger=Mock()):
            self.command.enabled = False
            bridge.sendDiscoveryMessages()
            topic = "homeassistant/number/boiler/ecs_priority_set/config"
            self.assertFalse(any(call.args[0] == topic for call in mqtt.publish.call_args_list))
            self.command.enabled = True
            bridge.sendDiscoveryMessages()
            config = next(json.loads(call.args[1]) for call in mqtt.publish.call_args_list
                          if call.args[0] == topic)
            self.assertEqual(config["command_topic"], "test/advanced/60/set")
            self.assertEqual(config["state_topic"], "test/advanced/60/confirmed")
            self.assertEqual((config["min"], config["max"], config["step"]), (0, 1, 1))
            self.assertEqual(config["availability_mode"], "all")
            self.assertFalse(config["retain"])
            self.assertFalse(config["optimistic"])

    def test_missed_readback_locks_and_does_not_replay(self):
        self.command.observe(1)
        self.command.enqueue(b"0", False)
        self.assertTrue(self.command.apply(self.bus, 10, self.clock))
        self.clock += 30
        self.command.observe(0)
        self.assertTrue(self.command.blocked)
        self.assertFalse(self.command.enqueue(b"1", False))
        self.assertFalse(self.command.apply(self.bus, 10, self.clock))
        self.bus.masterWriteAnalog.assert_called_once()


class PowerLoss(BaseException):
    pass


class SimulatedModbus:
    def __init__(self):
        self.registers = {59: 550, 60: 1, 62: 500, 96: 550, 427: 32}
        self.writes = []
        self.link = True
        self.preflight_available = True
        self.interrupt = None

    def masterReadAnalog(self, panel, address, count, timeout=None):
        if self.link and (address != 60 or self.preflight_available):
            return {i: self.registers.get(i, 0) for i in range(address, address + count)}

    def masterWriteAnalog(self, panel, address, values):
        if self.interrupt == "before":
            raise PowerLoss()
        self.writes.append((address, values[0]))
        self.registers[address] = values[0]
        if self.interrupt == "after":
            raise PowerLoss()
        return True


class OverrideIntegrationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "override.json"
        self.bridge = importlib.import_module("Diematic32MQTT")
        panel_class = self.bridge.Diematic3Panel.Diematic3Panel
        self.panel = panel_class.__new__(panel_class)
        self.panel.registers = {}
        self.panel.regulatorAddress = 10
        self.panel.availability = True
        self.panel.zoneCPump = 0
        self.bus = SimulatedModbus()
        self.panel.modBusInterface = self.bus
        self.now = 1800000000
        for name in ("time", "monotonic"):
            timer = patch(f"ecs_override.time.{name}", side_effect=lambda: self.now)
            timer.start()
            self.addCleanup(timer.stop)
        globals_ = patch.multiple(self.bridge, create=True, regulatorType="Diematic3", panel=self.panel,
                                  mqttTopicPrefix="test", logger=Mock())
        globals_.start()
        self.addCleanup(globals_.stop)
        self.restart()

    def restart(self, enabled=True, manual_enabled=True):
        self.panel.ecs_priority = EcsPriority()
        self.panel.ecs_priority.enabled = manual_enabled
        self.panel.ecs_priority.configure_override(self.path, enabled)
        self.bus.interrupt = None
        self.poll()

    def poll(self):
        self.now += 1
        self.assertTrue(self.panel.refreshRegisters())

    def status(self):
        return json.loads(self.bridge.read_confirmation(self.panel, self.now))["ecs_priority_override"]

    def send(self, payload=None, *, retain=False, duration=600, command_id="a"*32):
        msg = SimpleNamespace(topic="test/advanced/60/temporary/set", retain=retain,
                              payload=payload or json.dumps({"id": command_id, "gate": self.status()["gate"],
                                  "issued_at": self.now, "deadline": self.now + duration}).encode())
        self.bridge.paramSet(None, None, msg)
        return msg.payload

    def apply(self):
        return self.panel.ecs_priority.apply(self.bus, self.panel.regulatorAddress, self.now)

    def manual(self, payload=b"1", *, retain=False):
        message = SimpleNamespace(topic="test/advanced/60/set", payload=payload, retain=retain)
        self.bridge.paramSet(None, None, message)

    def start(self, duration=600):
        command = self.send(duration=duration)
        self.assertTrue(self.apply())
        self.assertEqual(self.status()["state"], "await_start")
        self.poll()
        self.assertEqual(self.status()["state"], "active")
        return command

    def test_one_write_each_and_late_off_does_not_end_the_cycle(self):
        self.send(retain=True)
        self.assertFalse(self.apply())
        old_off = {**self.bus.registers, 427: 0}
        old_at = self.now
        self.poll()
        command = self.start()
        self.send(command)
        self.assertFalse(self.panel.ecs_priority.enqueue(b"0", False))
        self.bus.registers[62] = 550
        self.poll()
        self.panel.ecs_priority.observe_poll(old_off, old_at)
        self.assertFalse(self.apply())
        self.assertEqual(self.bus.writes, [(60, 0)])
        self.bus.registers[427] = 0  # OFF after post-circulation.
        self.poll()
        self.assertTrue(self.apply())
        self.assertEqual(self.status()["state"], "await_return")
        self.poll()
        self.assertEqual(self.status()["state"], "restored")
        self.send(command)
        self.assertFalse(self.apply())
        self.assertEqual(self.bus.writes, [(60, 0), (60, 1)])

    def test_restart_with_queued_request_drops_it_without_writing(self):
        command = self.send()
        self.restart()
        self.send(command)
        self.assertFalse(self.apply())
        self.assertFalse(self.status()["ready"])
        self.assertEqual(self.status()["state"], "rejected")
        self.assertEqual(self.bus.writes, [])

    def test_restart_between_intent_and_ack_does_not_claim_ownership(self):
        for where in ("before", "after"):
            with self.subTest(where=where):
                self.send(command_id=("a" if where == "before" else "b")*32)
                self.bus.interrupt = where
                with self.assertRaises(PowerLoss):
                    self.apply()
                self.restart()
                self.assertEqual(self.status()["state"], "external" if where == "before" else "uncertain")
                self.bus.registers[427] = 0
                self.poll()
                self.assertFalse(self.apply())
                self.assertEqual(self.bus.writes, [] if where == "before" else [(60, 0)])
                self.bus.registers.update({60: 1, 427: 32})
                self.poll()

    def test_restart_after_ack_for_start_and_return(self):
        self.send()
        self.assertTrue(self.apply())
        self.restart(enabled=False)
        self.assertEqual(self.status()["state"], "active")
        self.bus.registers[427] = 0
        self.poll()
        self.assertTrue(self.apply())
        self.restart(enabled=False)
        self.assertEqual(self.status()["state"], "restored")
        self.assertFalse(self.apply())
        self.assertEqual(self.bus.writes, [(60, 0), (60, 1)])

    def test_restart_after_unacknowledged_return_reads_relative_without_replay(self):
        self.start()
        self.bus.registers[427] = 0
        self.poll()
        self.bus.interrupt = "after"
        with self.assertRaises(PowerLoss):
            self.apply()
        self.restart()
        self.assertEqual(self.status()["state"], "relative_observed")
        self.assertFalse(self.apply())
        self.assertEqual(self.bus.writes, [(60, 0), (60, 1)])

    def test_restart_at_return_intent_retries_only_the_attributed_return(self):
        self.start()
        self.bus.registers[427] = 0
        self.poll()
        self.bus.interrupt = "before"
        with self.assertRaises(PowerLoss):
            self.apply()
        self.restart()
        self.assertTrue(self.panel.ecs_priority.return_due())
        self.assertEqual(self.bus.writes, [(60, 0)])
        self.assertTrue(self.apply())
        self.poll()
        self.assertEqual(self.status()["state"], "restored")
        self.assertEqual(self.status()["return_source"], "recovery")
        self.assertEqual(self.bus.writes, [(60, 0), (60, 1)])

    def test_manual_relative_is_available_while_override_is_active(self):
        self.restart(manual_enabled=False)
        original = self.start()
        self.assertTrue(self.panel.ecs_priority.ready())
        self.manual(b"0")
        self.manual(retain=True)
        self.assertFalse(self.apply())
        self.manual()
        self.manual()
        self.assertTrue(self.apply())
        self.poll()
        self.assertEqual(self.status()["state"], "restored")
        self.assertEqual(self.status()["return_source"], "manual")
        self.send(original)
        self.send(command_id="b"*32)
        self.assertFalse(self.apply())
        self.assertEqual(self.bus.writes, [(60, 0), (60, 1)])

    def test_temporary_mode_rejects_unbounded_manual_zero_before_any_override(self):
        self.assertTrue(self.panel.ecs_priority.exposes_number())
        self.manual(b"0")
        self.assertFalse(self.apply())
        self.assertEqual(self.bus.writes, [])

    def test_zero_without_journal_raises_persistent_alert_and_never_auto_writes(self):
        self.bus.registers[60] = 0
        self.restart()
        self.assertEqual(self.status()["alert"], "unowned_zero")
        self.now += 4000
        self.restart()
        self.assertEqual(self.status()["alert"], "unowned_zero")
        client = Mock(brokerConnected=True)
        client.publish.return_value.rc = self.bridge.mqtt.MQTT_ERR_SUCCESS
        buffer = self.bridge.MessageBuffer(client)
        hass = self.bridge.Hassio.Hassio(client, "test", "boiler", "homeassistant")
        hass.availabilityInfo("status", "Online", "Offline")
        hass.setDevice("De Dietrich", "Diematic3", "boiler")
        self.panel.advanced_probe = SimpleNamespace(enabled=False)
        with patch.multiple(self.bridge, create=True, buffer=buffer, hassio=hass):
            self.bridge.publish_ecs_attention(self.panel.ecs_priority)
            buffer.send()
            self.bridge.sendDiscoveryMessages()
        calls = {call.args[0]: call.args[1:] for call in client.publish.call_args_list}
        state, qos, retained = calls["test/advanced/60/attention"]
        self.assertTrue(retained)
        self.assertIn("rétablir", json.loads(state)["action"])
        discovery = json.loads(calls["homeassistant/sensor/boiler/ecs_priority_attention/config"][0])
        self.assertNotIn("availability_topic", discovery)
        self.send()
        self.assertFalse(self.apply())
        self.assertEqual(self.bus.writes, [])
        self.bus.registers[60] = 1
        self.poll()
        self.assertIsNone(self.status()["alert"])

    def test_reconciles_old_returning_record_with_bounded_recovery(self):
        self.start()
        self.bus.registers[427] = 0
        self.poll()
        self.bus.interrupt = "before"
        with self.assertRaises(PowerLoss):
            self.apply()
        old = json.loads(self.path.read_text())
        for field in ("start_confirmed", "return_attempts", "manual_until", "last_manual_at", "return_source"):
            old.pop(field)
        self.path.write_text(json.dumps(old))
        self.restart()
        self.assertTrue(self.panel.ecs_priority.return_due())
        self.bus.interrupt = "before"
        with self.assertRaises(PowerLoss):
            self.apply()
        self.restart()
        self.assertEqual(self.status()["alert"], "return_not_confirmed")
        self.assertFalse(self.apply())
        self.assertEqual(self.bus.writes, [(60, 0)])

    def test_acknowledged_return_with_conflicting_readback_is_not_replayed(self):
        self.start()
        self.bus.registers[427] = 0
        self.poll()
        self.assertTrue(self.apply())
        self.bus.registers[60] = 0
        self.restart()
        self.assertEqual(self.status()["alert"], "return_not_confirmed")
        self.assertFalse(self.apply())
        self.assertEqual(self.bus.writes, [(60, 0), (60, 1)])

    def test_unattributed_start_can_be_resolved_by_explicit_manual_return(self):
        self.send()
        self.bus.interrupt = "after"
        with self.assertRaises(PowerLoss):
            self.apply()
        self.restart(manual_enabled=False)
        self.assertEqual(self.status()["alert"], "start_attribution_missing")
        self.assertFalse(self.apply())
        self.manual()
        self.assertTrue(self.apply())
        self.poll()
        self.assertEqual(self.status()["return_source"], "manual")
        self.assertEqual(self.status()["state"], "restored")
        self.assertIsNone(self.status()["alert"])
        self.assertEqual(self.bus.writes, [(60, 0), (60, 1)])

    def test_link_loss_at_deadline_then_restoration_without_restarting_same_charge(self):
        command = self.start(duration=20)
        self.now += 20
        self.bus.link = False
        self.assertFalse(self.panel.refreshRegisters())
        self.panel.ecs_priority.invalidate()
        self.assertEqual(self.status()["state"], "uncertain")
        self.assertFalse(self.apply())
        self.assertEqual(self.bus.writes, [(60, 0)])
        self.bus.link = True
        self.restart()
        self.bus.preflight_available = False
        self.assertTrue(self.apply())
        self.assertEqual(self.status()["state"], "uncertain")
        self.bus.preflight_available = True
        self.assertTrue(self.apply())
        self.poll()
        self.send(command)
        self.send(command_id="b"*32)
        self.assertFalse(self.apply())
        self.assertEqual(self.bus.writes, [(60, 0), (60, 1)])

    def test_external_change_in_preflight_is_preserved(self):
        self.start()
        self.bus.registers[427] = 0
        self.poll()
        self.bus.registers[60] = 2
        self.assertTrue(self.apply())
        self.poll()
        self.assertEqual(self.status()["state"], "external")
        self.assertEqual(self.bus.writes, [(60, 0)])
        self.assertEqual(self.bus.registers[60], 2)

    def test_pump_preflight_refuses_if_charge_ended_after_enqueue(self):
        self.send()
        self.bus.registers[427] = 0
        self.assertTrue(self.apply())
        self.assertEqual(self.status()["state"], "rejected")
        self.assertEqual(self.bus.writes, [])

    def test_new_charge_requires_a_new_gate_and_id(self):
        original = self.start()
        self.bus.registers[427] = 0
        self.poll()
        self.assertTrue(self.apply())
        self.poll()
        self.bus.registers[427] = 32
        self.poll()
        self.send(original)
        self.send()  # Fresh gate and timestamp, but the same ID.
        self.assertFalse(self.apply())
        self.send(command_id="b"*32)
        self.assertTrue(self.apply())
        self.assertEqual(self.bus.writes, [(60, 0), (60, 1), (60, 0)])
