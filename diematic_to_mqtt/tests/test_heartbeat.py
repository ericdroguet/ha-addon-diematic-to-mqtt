import pathlib,sys,unittest
from unittest.mock import patch
from types import SimpleNamespace
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'src'))
import Diematic32MQTT as bridge

class TestHeartbeat(unittest.TestCase):
    def setUp(self):
        self.messages=[]
        self.rc=0
        self.client=SimpleNamespace(brokerConnected=True,publish=self.publish)
        self.buffer=bridge.MessageBuffer(self.client)
        self.prefix=patch.object(bridge,'mqttTopicPrefix','test',create=True)
        self.prefix.start()
        self.addCleanup(self.prefix.stop)
    def publish(self,*args):
        self.messages.append(args)
        return SimpleNamespace(rc=self.rc)
    def update(self,t,value='4.3',heartbeat=True):
        with patch.object(bridge.time,'monotonic',return_value=t):
            self.buffer.update('ext/temp',value,heartbeat=heartbeat)
            self.buffer.send()
    def test_heartbeat_and_change(self):
        self.update(0)
        self.update(59)
        self.assertEqual(len(self.messages),1)
        self.update(60)
        self.assertEqual(len(self.messages),2)
        self.update(61,'4.4')
        self.assertEqual(len(self.messages),3)
    def test_no_heartbeat_when_offline_or_missing(self):
        self.update(0)
        self.update(60,heartbeat=False)
        self.assertEqual(len(self.messages),1)
        self.update(61,'')
        self.update(130,'')
        self.assertEqual(len(self.messages),2)
    def test_failed_publish_retried(self):
        self.rc=4
        self.update(0)
        self.rc=0
        self.update(1)
        self.assertEqual(len(self.messages),2)
    def test_no_unsolicited_heartbeat(self):
        self.update(0)
        with patch.object(bridge.time,'monotonic',return_value=120):
            self.buffer.send()
        self.assertEqual(len(self.messages),1)
