import pathlib
import sys
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from advanced_settings import AdvancedProbe


class BoilerMinimumTests(unittest.TestCase):
    def setUp(self):
        self.p = AdvancedProbe()
        self.p.enabled = self.p.minimum_enabled = True
        self.p.values[677] = (450, time.monotonic())
        self.bus = Mock()
        self.log = Mock()
        self.bus.masterWriteAnalog.return_value = True
        self.bus.masterReadAnalog.side_effect = [{677: 450}, {677: 300}]

    def apply(self):
        return self.p.apply_minimum(self.bus, 10, self.log, time.time())

    def test_roundtrip(self):
        self.assertTrue(self.p.queue_minimum(b'30.0'))
        self.assertTrue(self.apply())
        self.assertNotIn(677, self.p.values)
        self.p.poll(self.bus, 10, {}, self.log, time.time())
        self.assertEqual(self.p.messages(True)['advanced/677'], '30.0')
        self.assertTrue(self.p.can_write_minimum())
        self.assertFalse(self.apply())
        self.bus.masterWriteAnalog.assert_called_once_with(10, 677, [300])

    def test_guard(self):
        for v in (b'29', b'51', b'31.5', b'nan', b'inf', b''):
            self.assertFalse(self.p.queue_minimum(v))
        self.p.minimum_enabled = False
        self.assertFalse(self.p.queue_minimum(b'30'))
        self.p.minimum_enabled = True
        self.assertTrue(self.p.queue_minimum(b'30'))
        self.p.cancel_influence()
        self.assertFalse(self.apply())
        self.p.values[677] = (450, time.monotonic()-160)
        self.assertFalse(self.p.queue_minimum(b'30'))
        self.bus.masterWriteAnalog.assert_not_called()

    def test_conflict(self):
        self.bus.masterReadAnalog.side_effect = [{677: 420}]
        self.assertTrue(self.p.queue_minimum(b'30'))
        self.assertFalse(self.apply())
        self.bus.masterWriteAnalog.assert_not_called()

    def test_unconfirmed(self):
        self.bus.masterReadAnalog.side_effect = [{677: 450}, {677: 450}]
        self.assertTrue(self.p.queue_minimum(b'30'))
        self.assertTrue(self.apply())
        self.p.poll(self.bus, 10, {}, self.log, time.time())
        self.assertTrue(self.p.minimum_blocked)
        self.assertFalse(self.p.queue_minimum(b'30'))
        self.bus.masterWriteAnalog.assert_called_once()

    def test_entry(self):
        import Diematic32MQTT as bridge
        msg = Mock(topic='test/advanced/677/set', payload=b'30', retain=True, dup=False)
        with patch.multiple(bridge, create=True, regulatorType='Diematic3', mqttTopicPrefix='test',
                            panel=Mock(availability=True, advanced_probe=self.p), logger=self.log):
            bridge.paramSet(None, None, msg)
            self.assertIsNone(self.p.minimum_pending)
            msg.retain, msg.dup = False, True
            bridge.paramSet(None, None, msg)
            self.assertIsNone(self.p.minimum_pending)
            msg.dup = False
            bridge.paramSet(None, None, msg)
            self.assertEqual(self.p.minimum_pending[0], 300)

    def test_discovery_only_opt_in_nonoptimistic(self):
        import json
        import Diematic32MQTT as bridge
        mqtt=Mock()
        hass=bridge.Hassio.Hassio(mqtt,"test","boiler","homeassistant")
        hass.availabilityInfo("status","Online","Offline")
        hass.setDevice("De Dietrich","Diematic3","boiler")
        panel=Mock(advanced_probe=self.p)
        panel.ecs_priority.exposes_number.return_value=False
        panel.ecs_priority.override_status.return_value=None
        topic="homeassistant/number/boiler/boiler_min_temp_set/config"
        with patch.multiple(bridge,create=True,regulatorType="Diematic3",panel=panel,hassio=hass,logger=self.log):
            self.p.minimum_enabled=False
            bridge.sendDiscoveryMessages()
            self.assertFalse(any(c.args[0]==topic for c in mqtt.publish.call_args_list))
            self.p.minimum_enabled=True
            bridge.sendDiscoveryMessages()
            conf=next(json.loads(c.args[1]) for c in mqtt.publish.call_args_list if c.args[0]==topic)
            self.assertEqual(conf["command_topic"],"test/advanced/677/set")
            self.assertEqual(conf["state_topic"],"test/advanced/677")
            self.assertEqual((conf["min"],conf["max"],conf["step"]),(30,50,1))
            self.assertFalse(conf["optimistic"])
            self.assertFalse(conf["retain"])
            self.assertEqual(conf["availability"][-1]["topic"],"test/advanced/677/write_availability")

