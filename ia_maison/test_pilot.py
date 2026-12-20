import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock
import app
import pilot
import house_control as h
import test_circuit_supervised_main as main
from test_circuit_c import CircuitFixture, SCHEDULE
from test_boost_fixtures import iso

class PilotTest(unittest.TestCase):
    def test_closed(self):
        with tempfile.TemporaryDirectory() as d:
            opts = dict(circuit_c_schedule=SCHEDULE)
            self.assertFalse(pilot.settings(opts,Path(d))["house_control_enabled"])
            with self.assertRaises(ValueError):
                pilot.settings(dict(opts,enabled=True),Path(d))
            opts.update(enabled=True,trial=True,profile_seed=json.dumps(dict(schema=1,rooms={e:{} for e in h.DANFOSS})))
            s=pilot.settings(opts,Path(d))
            self.assertEqual(s["circuit_c_supervised_trial"],"armed")
            self.assertEqual(s["circuit_c_maximum"],23.)

    def test_guard(self):
        b=pilot.Transport("fake")
        with patch.object(b,"clear",return_value=False):
            with self.assertRaises(ValueError):
                b.write(h.SALON,22.,21.5)
        with patch.object(b,"clear",return_value=True):
            for eid in (h.DAY,h.LEAD,h.FOLLOWER):
                with self.assertRaises(ValueError):
                    b.write(eid,22,21.5)
            for pair in [(230,235),(230,225),(225,230)]:
                with self.assertRaises(ValueError):
                    b.write_circuit("topic",dict(before=pair[0],target=pair[1],regime="day",owner=None))

    def test_owned_return(self):
        case=main.SupervisedCircuitMainTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.use_icon()
        original=case.acquisition
        def read():
            raw=original()
            row=case.sim.rows[h.SALON]
            row["last_reported"]=iso(main.lab.T+306*((case.sim.now-main.lab.T)//306))
            return raw
        case.acquisition=read
        with patch.object(app,"Coordinator",pilot.Pilot),patch.object(app,"HouseBackend",pilot.Transport),patch.object(pilot.Transport,"clear",return_value=True):
            case.run_addon(use_probe="salon_tv_icon",minutes=165)
        self.assertEqual([(c["before"],c["target"]) for c in case.sim.applied],[(230,225),(225,230)])
        self.assertEqual(case.sim.applied[0]["operation"],"trial")
        self.assertEqual(case.sim.applied[1]["owner"],case.sim.applied[0]["id"])

class Local(CircuitFixture,unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.proof["zone_c_bridge"].update(trial_guard_version=2,trial_guard={"state":"idle"})
        self.house=pilot.Pilot(self.path,self.backend,True,adaptive_c=self.config,
            circuit_c_supervised_trial="armed",valeric_danfoss=True,circuit_c_ambient_sources={h.SALON:h.SALON})
        self.backend.write=Mock(return_value=None)
        self.backend.write_circuit=Mock()
        self.zone=next(e for e in h.DANFOSS if e!=h.SALON and e in self.rows)
        self.rows[self.zone]["attributes"].update(current_temperature=20.6,hvac_action="heating")

    def test_local(self):
        for m in range(25):
            self.tick(m)
            if self.backend.write.called: break
        self.backend.write.assert_called_once_with(self.zone,22.,21.5)
        self.backend.write_circuit.assert_not_called()

    def test_busy(self):
        self.proof["zone_c_bridge"]["trial_guard"]["state"]="active"
        for m in range(25):
            self.tick(m)
        self.backend.write.assert_not_called()
        self.backend.write_circuit.assert_not_called()
