import pathlib
import sys
import time
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'src'))
from outdoor_frost import OutdoorFrost


class OutdoorTests(unittest.TestCase):
    def setUp(self):
        self.guard = OutdoorFrost()
        self.guard.enabled = True
        self.r = {3:1422, 9:100, 37:160, 75:600, 427:1}
        self.p = Mock(availability=True, last_complete_read_at=time.time(), registers=self.r,
                      masterTime=time.time(), regulatorAddress=10, outdoor_frost=self.guard)
        self.bus = self.p.modBusInterface
        self.bus.masterReadAnalog.return_value = self.r.copy()
        self.msg = Mock(payload=f'10-to-3:{int(time.time())}'.encode(), retain=False, dup=False,
                        topic='test/advanced/9/set')

    def test_command(self):
        import Diematic32MQTT as bridge
        with patch.multiple(bridge, create=True, regulatorType='Diematic3', mqttTopicPrefix='test',
                            panel=self.p, logger=self.p.logger):
            bridge.paramSet(None,None,self.msg)
        self.assertTrue(self.guard.apply(self.p))
        self.bus.masterWriteAnalog.assert_called_once_with(10,9,[30])
        self.assertFalse(self.guard.queue(self.p,self.msg))
        self.assertEqual(self.r[9],100)
        self.guard.observe({9:30},self.p.logger)
        self.assertFalse(self.guard.awaiting)
        self.p.logger.info.assert_called_once()

    def test_conditions(self):
        for k,v in [(3,1421),(9,30),(427,8),(427,4),(427,64),(75,710)]:
            with patch.dict(self.r,{k:v}):
                self.assertFalse(self.guard.queue(self.p,self.msg))
        self.guard.enabled = False
        self.assertFalse(self.guard.queue(self.p,self.msg))
        self.bus.masterWriteAnalog.assert_not_called()

    def test_replay(self):
        for k,v in [('dup',True),('retain',True),('payload',b'10-to-3:1'),('payload',b'0')]:
            with patch.object(self.msg,k,v):
                self.assertFalse(self.guard.queue(self.p,self.msg))
        self.assertTrue(self.guard.queue(self.p,self.msg))
        self.guard.cancel()
        self.assertFalse(self.guard.apply(self.p))

    def test_preflight(self):
        for reply in [None, {3:1422,9:90},{3:0,9:100}]:
            self.bus.masterReadAnalog.return_value = reply
            self.assertTrue(self.guard.queue(self.p,self.msg))
            self.assertFalse(self.guard.apply(self.p))
        self.bus.masterWriteAnalog.assert_not_called()

    def test_no_retry(self):
        self.bus.masterWriteAnalog.return_value = False
        self.assertTrue(self.guard.queue(self.p,self.msg))
        self.assertTrue(self.guard.apply(self.p))
        self.guard.observe(self.r,self.p.logger)
        self.assertFalse(self.guard.queue(self.p,self.msg))
        self.assertFalse(self.guard.apply(self.p))
        self.bus.masterWriteAnalog.assert_called_once()
