import pathlib
import sys
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from advanced_settings import AdvancedProbe

class RoomInfluenceTests(unittest.TestCase):
    def setUp(self):
        self.p = AdvancedProbe()
        self.p.enabled = True
        self.p.influence_enabled = True
        self.p.values[668] = (0, 100)
        self.bus = Mock()
        self.log = Mock()
        self.now = 100
        self.enterContext(patch("advanced_settings.time.monotonic", side_effect=lambda: self.now))
        self.enterContext(patch("advanced_settings.time.time", side_effect=lambda: self.now))

    def test_roundtrip_zero_one_zero_with_confirmation(self):
        for before, target in [(0, 1), (1, 0)]:
            self.bus.masterReadAnalog.side_effect = [{668:before},{668:target}]
            self.bus.masterWriteAnalog.return_value = True
            self.assertTrue(self.p.queue_influence(str(target).encode(), self.log))
            self.assertFalse(self.p.queue_influence(str(target).encode(), self.log))
            self.assertTrue(self.p.apply_influence(self.bus, 10, self.log, self.now))
            self.assertEqual(self.p.messages(True)["advanced/668"], "")
            self.assertEqual(self.p.messages(True)["advanced/668/write_availability"],"Offline")
            self.p.poll(self.bus,10,{},self.log,self.now)
            self.assertEqual(self.p.messages(True)["advanced/668"],str(target))
            self.assertTrue(self.p.can_write_influence())
        self.assertEqual([x.args for x in self.bus.masterWriteAnalog.call_args_list], [(10,668,[1]),(10,668,[0])])

    def test_invalid_disabled_stale_and_non_trial_value(self):
        for payload in [b"nan",b"inf",b"2",b"-1",b"0.5",b"x"]:
            self.assertFalse(self.p.queue_influence(payload,self.log))
        self.p.influence_enabled=False
        self.assertFalse(self.p.queue_influence(b"1",self.log))
        self.p.influence_enabled=True
        self.p.values[668]=(3,100)
        self.assertFalse(self.p.queue_influence(b"1",self.log))
        self.p.values[668]=(0,100)
        self.now=251
        self.assertFalse(self.p.queue_influence(b"1",self.log))
        self.bus.masterWriteAnalog.assert_not_called()

    def test_expired_disconnected_busy_and_changed(self):
        self.assertTrue(self.p.queue_influence(b"1",self.log))
        self.assertFalse(self.p.apply_influence(self.bus,10,self.log,self.now-2))
        self.now=131
        self.assertFalse(self.p.apply_influence(self.bus,10,self.log,self.now))
        self.assertTrue(self.p.queue_influence(b"1",self.log))
        self.p.cancel_influence()
        self.assertFalse(self.p.apply_influence(self.bus,10,self.log,self.now))
        self.assertTrue(self.p.queue_influence(b"1",self.log))
        self.bus.masterReadAnalog.return_value={668:1}
        self.assertFalse(self.p.apply_influence(self.bus,10,self.log,self.now))
        self.assertEqual(self.p.messages(True)["advanced/668"],"1")
        self.bus.masterWriteAnalog.assert_not_called()

    def test_bad_preflight_latches(self):
        self.assertTrue(self.p.queue_influence(b"1",self.log))
        self.bus.masterReadAnalog.return_value={668:65535}
        self.assertFalse(self.p.apply_influence(self.bus,10,self.log,self.now))
        self.assertTrue(self.p.influence_blocked)
        self.bus.masterWriteAnalog.assert_not_called()

    def test_mismatch_and_no_ack_do_not_retry(self):
        for ack, actual in [(True,0),(False,1)]:
            self.p = AdvancedProbe()
            self.p.enabled=self.p.influence_enabled=True
            self.p.values[668]=(0,self.now)
            self.bus.reset_mock()
            self.bus.masterReadAnalog.side_effect=[{668:0},{668:actual}]
            self.bus.masterWriteAnalog.return_value=ack
            self.assertTrue(self.p.queue_influence(b"1",self.log))
            self.assertTrue(self.p.apply_influence(self.bus,10,self.log,self.now))
            self.p.poll(self.bus,10,{},self.log,self.now)
            self.assertTrue(self.p.influence_blocked)
            self.assertFalse(self.p.queue_influence(b"0",self.log))
            self.bus.masterWriteAnalog.assert_called_once_with(10,668,[1])

    def test_readback_deadline_never_resends(self):
        self.bus.masterReadAnalog.return_value={668:0}
        self.bus.masterWriteAnalog.return_value=True
        self.assertTrue(self.p.queue_influence(b"1",self.log))
        self.assertTrue(self.p.apply_influence(self.bus,10,self.log,self.now))
        self.now+=151
        self.bus.masterReadAnalog.return_value={619:500,620:700}
        self.p.poll(self.bus,10,{44:500},self.log,self.now)
        self.assertTrue(self.p.influence_blocked)
        self.bus.masterWriteAnalog.assert_called_once_with(10,668,[1])

    def test_same_value_no_write(self):
        self.assertTrue(self.p.queue_influence(b"0",self.log))
        self.bus.masterReadAnalog.return_value={668:0}
        self.assertFalse(self.p.apply_influence(self.bus,10,self.log,self.now))
        self.bus.masterWriteAnalog.assert_not_called()

    def test_entry_point_rejects_retained_and_disabled(self):
        import Diematic32MQTT as bridge
        panel=Mock()
        panel.advanced_probe.influence_enabled=True
        msg=Mock(topic="home/heater/boiler/advanced/668/set",payload=b"1",retain=True)
        with patch.object(bridge,"panel",panel,create=True), patch.object(bridge,"mqttTopicPrefix","home/heater/boiler",create=True), patch.object(bridge,"regulatorType","Diematic3",create=True), patch.object(bridge,"logger",self.log,create=True), patch.object(bridge,"self_advanced_write_enabled",return_value=True):
            bridge.paramSet(None,None,msg)
            panel.request_room_influence.assert_not_called()
            msg.retain=False
            panel.advanced_probe.influence_enabled=False
            bridge.paramSet(None,None,msg)
            panel.request_room_influence.assert_not_called()
            panel.advanced_probe.influence_enabled=True
            bridge.paramSet(None,None,msg)
            panel.request_room_influence.assert_called_once_with(b"1")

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
        topic="homeassistant/number/boiler/zone_c_room_influence_set/config"
        with patch.multiple(bridge,create=True,regulatorType="Diematic3",panel=panel,hassio=hass,logger=self.log):
            self.p.influence_enabled=False
            bridge.sendDiscoveryMessages()
            self.assertFalse(any(c.args[0]==topic for c in mqtt.publish.call_args_list))
            self.p.influence_enabled=True
            bridge.sendDiscoveryMessages()
            conf=next(json.loads(c.args[1]) for c in mqtt.publish.call_args_list if c.args[0]==topic)
            self.assertEqual(conf["command_topic"],"test/advanced/668/set")
            self.assertEqual(conf["state_topic"],"test/advanced/668")
            self.assertEqual((conf["min"],conf["max"],conf["step"]),(0,1,1))
            self.assertFalse(conf["optimistic"])
            self.assertFalse(conf["retain"])
            self.assertEqual(conf["availability"][-1]["topic"],"test/advanced/668/write_availability")

    def test_blocks_concurrent_advanced_write(self):
        self.p.expected_max=750
        self.assertFalse(self.p.queue_influence(b"1",self.log))
        self.p.expected_max=None
        self.p.expected_band=140
        self.assertFalse(self.p.queue_influence(b"1",self.log))
        self.bus.masterWriteAnalog.assert_not_called()

if __name__ == '__main__':
    unittest.main()
