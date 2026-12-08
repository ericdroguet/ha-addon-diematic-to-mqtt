import importlib
from pathlib import Path
import sys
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
