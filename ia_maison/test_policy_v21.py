import unittest
from unittest.mock import Mock, patch
import test_pilot
import test_circuit_c as fixture
import house_control as h
import pilot
import policy_v21


class Adaptive(unittest.TestCase):
    def setUp(self):
        self.x = x = test_pilot.Range("test_down_and_restart")
        self.addCleanup(x.doCleanups)
        with patch.object(pilot,"ContinuousPilot",pilot.AdaptivePilot):
            x.setUp()
        x.backend.write = Mock(return_value=None)

    def room(self, eid, temp, action="heating"):
        self.x.rows["climate."+eid]["attributes"].update(current_temperature=temp,hvac_action=action)

    def begin(self):
        self.x.tick(0)
        self.x.tick(1)
        return [v["target"] for v in self.x.actions]

    def test_down_confirm_and_restore(self):
        x=self.x
        self.assertEqual(self.begin(),[225])
        x.apply_command()
        x.tick(2)
        self.assertEqual(x.house.data["phase"],"active")
        self.room("salon_tv",20.9)
        x.tick(3)
        self.assertEqual([a["target"] for a in x.actions],[225,230])
        x.apply_command()
        x.tick(4)
        self.assertEqual(x.house.data["circuit_c"]["day"]["attempts"][-1]["setting"],22.5)

    def test_collective(self):
        self.room("cuisine_2",21)
        self.room("sejour",21.1)
        self.room("chambre_invite",23,"idle")
        self.assertEqual(self.begin(),[235])
        self.x.backend.write.assert_not_called()
        self.x.apply_command()
        self.x.tick(2)
        self.x.tick(3)
        self.assertEqual(self.x.house.data["phase"],"active")
        self.room("chambre_invite",23.3,"idle")
        self.x.tick(4)
        self.assertEqual(self.x.actions[-1]["target"],230)

    def test_sleep(self):
        self.x.rows[h.HOUSE_STATE]["state"]="asleep"
        self.room("chambre_octave",21.1)
        self.assertEqual(self.begin(),[])
        self.x.backend.write.assert_called_once_with("climate.chambre_octave",22.,21.5)

    def test_absence(self):
        self.x.rows[h.HOUSE_STATE]["state"]="away"
        self.assertEqual(self.begin(),[])
        self.x.backend.write.assert_not_called()

    def test_stale(self):
        def slow(rows,now):
            original(rows,now)
            rows["climate.chambre_invite"]["last_reported"]=fixture.iso(now-1500)
        original=fixture.advance
        with patch.object(fixture,"advance",side_effect=slow):
            self.assertEqual(self.begin(),[225])
            self.x.apply_command()
            self.x.tick(2)
            self.assertEqual(self.x.house.data["phase"],"active")

    def test_tenth_is_not_a_veto(self):
        self.room("bureau",21.4)
        self.assertEqual(self.begin(),[225])

    def test_manual(self):
        self.x.rows[h.DANFOSS["climate.chambre_invite"]]["state"]="manual"
        self.assertEqual(self.begin(),[])

    def test_flow(self):
        self.x.proof["zone_c_pump"]="off"
        self.assertEqual(self.begin(),[])

    def test_uncertainty(self):
        p={"zone":"climate.sejour","want":22.}
        memory=self.x.house.learn(p,{"at":self.x.origin,"result":"effet_non_mesurable"})
        self.assertIn("last_inconclusive",memory[h.trial_key(p["zone"],22.)])

    def test_no_energy_claim_without_baseline(self):
        self.room("sejour",21.7,"idle")
        x=self.x
        self.assertEqual(self.begin(),[225])
        x.apply_command()
        for minute in range(2,93):
            x.tick(minute)
        self.assertEqual(x.house.data["phase"],"idle")
        saved=x.house.data["circuit_c"]["day"]
        self.assertEqual(saved["validated"]["energy"],"non_concluant")
        self.assertEqual(saved["attempts"][-1]["outcome"],"non_concluant")
        self.room("sejour",21.7,"idle")
        x.tick(93)
        self.assertEqual(x.house.last["adaptive_circuit"]["reason"],"marge_apres_essai_non_concluant")
        self.assertEqual(len(x.actions),1)

    def test_programme_and_slope(self):
        self.assertLess(policy_v21.delay(dict(gap=.5,slope_30m=-.1)),
                        policy_v21.delay(dict(gap=.5,slope_30m=.2)))
        self.room("sejour",21.5,"idle")
        self.room("cuisine_2",21.5,"idle")
        self.assertEqual(self.begin(),[])

    def test_critical_stale_then_one_report(self):
        original=fixture.advance
        def slow(rows,now):
            original(rows,now)
            rows[h.SALON]["last_reported"]=fixture.iso(now-1500)
        with patch.object(fixture,"advance",side_effect=slow):
            self.assertEqual(self.begin(),[])
        self.x.tick(2)
        self.assertEqual([a["target"] for a in self.x.actions],[225])

    def test_simultaneous_ecs(self):
        self.x.proof["hot_water_pump"]="on"
        self.assertEqual(self.begin(),[225])
