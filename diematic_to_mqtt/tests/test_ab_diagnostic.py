import json
import pathlib
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from ab_diagnostic import ABDiagnostic, TOPIC
from advanced_settings import AdvancedProbe

class TestABDiagnostic(unittest.TestCase):
    def setUp(self):
        self.p = AdvancedProbe()
        self.p.enabled = True
        self.p.ab_diagnostic.enabled = True
        self.p.next_read = 10000
        self.i = Mock()
        self.logger = Mock()
        self.core = {3:1422,14:215,15:175,16:55,17:8,21:574,23:200,24:160,26:1,32:0,427:16,428:0}

    def poll(self, t, core=None):
        with patch("advanced_settings.time.monotonic", return_value=t), patch("advanced_settings.time.time", return_value=t):
            self.p.poll(self.i, 10, self.core if core is None else core, self.logger, t)
            return self.p.ab_diagnostic.messages(True)

    def test_reads_alternate_without_writes_and_preserve_raw(self):
        self.i.masterReadAnalog.side_effect = [{289:0,290:65535,291:300,292:400}, {264:3}, {615:574,616:65535,617:0}]
        m=json.loads(self.poll(100)[TOPIC])
        self.assertEqual(m["a_calculated_low_candidate_c"],57.4)
        self.assertEqual(m["a_pump_command"],True)
        self.assertEqual(m["b_pump_command"],False)
        self.assertEqual(m["tpc_raw"]["289"],0)
        self.assertEqual(m["tpc_raw"]["290"],65535)
        self.assertIsNone(m["tpc_a_day_c"])
        self.assertIsNone(m["tpc_a_night_c"])
        self.assertEqual(m["tpc_b_day_c"],30)
        self.poll(159)
        self.assertEqual(self.i.masterReadAnalog.call_count,1)
        self.poll(160)
        m=json.loads(self.poll(220)[TOPIC])
        self.assertEqual(m["a_calculated_615_c"],57.4)
        self.assertEqual(m["b_calculated_617_c"],0)
        self.assertEqual(m["calculated_read_at"],220)
        self.assertEqual(m["tpc_read_at"],100)
        self.assertEqual([(c.args[1],c.args[2]) for c in self.i.masterReadAnalog.call_args_list],[(289,4),(264,1),(615,3)])
        self.i.masterWriteAnalog.assert_not_called()

    def test_failures_isolated_and_stale_state(self):
        self.i.masterReadAnalog.side_effect=[None,{264:3},{615:65535,616:65535,617:0}]
        self.p.values[678]=(700,100)
        m=json.loads(self.poll(100)[TOPIC])
        self.assertIsNone(m["tpc_read_at"])
        self.assertFalse(self.p.stopped)
        self.assertEqual(self.p.ab_diagnostic.retry_at[289],160)
        self.poll(160)
        m=json.loads(self.poll(220)[TOPIC])
        self.assertIsNone(m["a_calculated_615_c"])
        self.assertEqual(m["b_calculated_617_c"],0)
        with patch("advanced_settings.time.monotonic",return_value=700):
            self.assertEqual(self.p.ab_diagnostic.messages(True)[TOPIC+"/availability"],"Offline")
        self.assertEqual(self.p.ab_diagnostic.messages(False)[TOPIC+"/availability"],"Offline")
        self.i.masterWriteAnalog.assert_not_called()

    def test_wrong_controller_and_default_disabled(self):
        self.i.masterReadAnalog.return_value={264:3}
        self.assertEqual(self.poll(100,{3:100})[TOPIC+"/availability"],"Offline")
        self.assertEqual(self.i.masterReadAnalog.call_args.args[1],264)
        self.p.ab_diagnostic.enabled=False
        self.i.masterReadAnalog.return_value={266:120}
        self.assertEqual(self.poll(160)[TOPIC+"/availability"],"Offline")
        self.assertEqual(self.i.masterReadAnalog.call_args.args[1],266)
        self.i.masterWriteAnalog.assert_not_called()

    def test_master_window_and_readback_priority(self):
        with patch("advanced_settings.time.monotonic",return_value=100),patch("advanced_settings.time.time",return_value=100):
            self.p.poll(self.i,10,self.core,self.logger,98)
        self.i.masterReadAnalog.assert_not_called()

if __name__ == "__main__":
    unittest.main()
