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

class TestReadConfirmation(unittest.TestCase):
    def test_read_stamp_and_values(self):
        import json
        p=SimpleNamespace(availability=True,last_complete_read_at=1000,
            registers={7:46,45:528,62:547,75:565,44:540,427:32,428:32},
            extTemp=4.6,zoneCDepartureTemp=52.8,hotWaterTemp=54.7,
            temp=56.5,zoneCTargetTemp=54.,zoneCPump=1)
        d=json.loads(bridge.read_confirmation(p,1060))
        self.assertEqual(d["read_at"],1000)
        self.assertEqual(d["zone_c_pump"],"on")
        self.assertEqual(d["hot_water_pump"],"on")
        self.assertEqual(d["ext_temp"],4.6)
        self.assertEqual(bridge.read_confirmation(p,1121),"")
        p.availability=False
        self.assertEqual(bridge.read_confirmation(p,1060),"")
        p.availability=True
        p.registers[427]=65535
        self.assertNotIn("hot_water_pump",json.loads(bridge.read_confirmation(p,1060)))

    def test_verified_circuit_proof_uses_current_registers_and_fresh_limits(self):
        import json
        from unittest.mock import patch
        from circuit_c_commands import CircuitCommands

        commands = CircuitCommands()
        commands.owner = ("a"*32,225)
        p = SimpleNamespace(availability=True,last_complete_read_at=1000,
            registers={35:225,36:230,38:4},circuit_commands=commands,
            advanced_probe=SimpleNamespace(values={620:(603,500),671:(700,500),678:(750,350)}))
        with patch.object(bridge.time,"monotonic",return_value=501):
            proof = json.loads(bridge.read_confirmation(p,1060,"heater/boiler/zoneC/verified/set"))
        self.assertEqual(proof["zone_c_owners"],{"day":"a"*32})
        self.assertEqual(proof["zone_c_native_regime"],"day")
        self.assertEqual(proof["zone_c_bridge"],{"gate":commands.gate,"state":"ready"})
        self.assertEqual((proof["zone_c_day"],proof["zone_c_night"]),(22.5,23.))
        self.assertEqual(proof["boiler_target_temp"],60.3)
        self.assertEqual(proof["zone_c_max_departure"],70.)
        self.assertNotIn("boiler_max_temp",proof)
