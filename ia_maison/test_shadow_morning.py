import unittest
from datetime import datetime

import house_control as h
from shadow_autonomy import AutonomousReplay
from shadow_morning import mornings, estimate
from test_circuit_c import CircuitFixture, SCHEDULE, iso


class MorningTest(CircuitFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.origin = datetime(2026,12,5,4,30,tzinfo=h.PARIS).timestamp()
        self.rows[SCHEDULE]["last_changed"] = iso(self.origin-3600)
        self.rows[SCHEDULE]["attributes"]["next_event"] = iso(self.origin+9*3600)
        self.zone = next(e for e in h.DANFOSS if e != h.SALON)
        self.room = self.rows[self.zone]["attributes"]
        self.room.update(current_temperature=21., temperature=19., away_setpoint=19.,
                         schedule={d:["07:00-22:00"] for d in h.DAYS})
        self.weather.update(sun=-10, ghi=0)
        self.samples = [dict(start=self.origin-i*86400, end=self.origin-i*86400+7200,
                             target=21.5, reduced=19., initial=21.) for i in range(1,4)]
        self.house = AutonomousReplay(self.path.parent, SCHEDULE, mornings={self.zone:self.samples})
        self.house.activate(self.origin)

    def simulate(self, end, start=0):
        for i in range(start,end+1):
            self.tick(i)
            self.assertIsNone(self.house.error)
        return self.house.morning.targets

    def test_virtual_target_stops_on_comfort_and_no_retry(self):
        self.assertFalse(self.simulate(29))
        self.assertEqual(self.simulate(30,30), {self.zone:21.5}, self.house.explanation)
        self.assertEqual(self.room["temperature"],19.)
        self.room["current_temperature"]=21.5
        self.assertFalse(self.simulate(31,31))
        self.room["current_temperature"]=21.
        self.assertFalse(self.simulate(32,32))
        self.assertEqual(self.house.morning.events[-1]["reason"], "cible_atteinte")
        self.assertFalse(self.house.backend.commands)

    def test_manual_override(self):
        self.simulate(30)
        self.rows[h.DANFOSS[self.zone]]["state"]="manual"
        self.assertFalse(self.simulate(31,31))
        self.assertEqual(self.house.morning.events[-1]["reason"], "interruption")

    def test_natural_rise(self):
        self.simulate(29)
        self.room["current_temperature"]=21.2
        self.assertFalse(self.simulate(30,30))
        self.assertEqual(self.house.explanation["morning"][self.zone]["reason"],"remontee_sans_demande")

    def test_future_and_unfinished_mornings_do_not_count(self):
        self.samples[-1].update(start=self.origin, end=self.origin+7200)
        self.assertFalse(self.simulate(31))
        self.assertEqual(self.house.explanation["morning"][self.zone]["mornings"], 2)

    def test_handover(self):
        self.assertTrue(self.simulate(149))
        self.room["temperature"]=21.5
        self.assertFalse(self.simulate(150,150))
        self.assertEqual(self.house.morning.events[-1]["reason"],"relais_programme")

    def test_reject_changed_target(self):
        def event(hour, goal, temp):
            return dict(last_updated=iso(self.origin+hour*3600), state="auto",
                        attributes=dict(temperature=goal, current_temperature=temp, room_state="Normal",
                                        schedule_today=["07:00-22:00"], hvac_action="heating"))
        series = [event(0,19,21),event(2.5,21.5,21),event(4,21.5,21.5)]
        self.assertEqual(len(mornings(series)),1)
        series.insert(2,event(3,22,21))
        self.assertFalse(mornings(series))

    def test_hot_water_blocks_virtual_start(self):
        self.simulate(29)
        self.proof["hot_water_pump"]="on"
        self.assertFalse(self.simulate(30,30))

    def test_lost_report_ends_virtual_target(self):
        self.assertTrue(self.simulate(30))
        deliver = self.deliver_flow
        def missing(now):
            deliver(now)
            self.rows[self.zone].pop("last_reported", None)
        self.deliver_flow = missing
        self.assertFalse(self.simulate(31,31))

    def test_observed_gap_at_handover(self):
        self.simulate(149)
        self.room.update(temperature=21.5, current_temperature=21.3)
        self.simulate(150,150)
        event = self.house.morning.events[-1]
        self.assertEqual((event["assessment"], event["gap_at_schedule"]), ("deficit", .2))

    def test_cap(self):
        for sample in self.samples:
            sample["end"] += 7200
        self.simulate(20)
        forecast = self.house.explanation["morning"][self.zone]
        self.assertTrue(forecast["capped"])
        self.assertEqual(forecast["lead_s"],10800)

    def pause(self, minute=31):
        self.assertTrue(self.simulate(minute-1))
        self.proof["hot_water_pump"] = "on"
        self.assertFalse(self.simulate(minute, minute))
        self.assertEqual(self.house.explanation["morning"][self.zone]["status"], "pause")
        self.proof["hot_water_pump"] = "off"

    def test_hot_water_resumes_once_with_original_deadline(self):
        self.pause()
        self.assertFalse(self.simulate(33,32))
        self.assertEqual(self.simulate(34,34), {self.zone:21.5})
        self.assertEqual(self.house.explanation["morning"][self.zone]["cause"], "reprise")
        self.assertTrue(self.simulate(149,35))
        self.room.update(temperature=21.5, current_temperature=21.4)
        self.assertFalse(self.simulate(150,150))
        event = self.house.morning.events[-1]
        self.assertEqual(event["pause_at"], self.origin+31*60)
        self.assertEqual(event["resumed_at"], self.origin+34*60)
        self.assertEqual(event["until"], event["ended"])
        self.assertEqual(event["assessment"], "deficit")
        self.assertFalse(self.house.backend.commands)

    def test_cool_water_resumes_after_two_distinct_publications(self):
        deliver = self.deliver_flow
        def every_five(now):
            deliver(now)
            self.rows[self.zone]["last_reported"] = iso(self.origin+300*int((now-self.origin)//300))
        self.deliver_flow = every_five
        self.assertTrue(self.simulate(30))
        self.proof["zone_c_departure_temp"] = 42
        self.assertFalse(self.simulate(31,31))
        self.proof["zone_c_departure_temp"] = 52
        self.assertFalse(self.simulate(39,32))
        self.assertEqual(self.simulate(40,40), {self.zone:21.5})

    def test_aube_rechecks_trend(self):
        self.assertTrue(self.simulate(30))
        self.weather.update(sun=1, ghi=200)
        self.assertTrue(self.simulate(31,31))
        self.room["current_temperature"] = 21.2
        self.assertFalse(self.simulate(32,32))
        self.assertEqual(self.house.explanation["morning"][self.zone]["cause"], "remontee_sans_demande")
        self.room["current_temperature"] = 21.5
        self.assertFalse(self.simulate(33,33))
        self.assertEqual(self.house.morning.events[-1]["reason"], "cible_atteinte")

    def test_second_interruption_is_terminal(self):
        self.pause()
        self.assertTrue(self.simulate(34,32))
        self.proof["zone_c_departure_temp"] = 42
        self.assertFalse(self.simulate(35,35))
        self.proof["zone_c_departure_temp"] = 52
        self.assertFalse(self.simulate(60,36))
        self.assertEqual(self.house.morning.events[-1]["cause"], "reprise_deja_utilisee")

    def test_override_during_pause_is_terminal(self):
        self.pause()
        self.rows[h.DANFOSS[self.zone]]["state"] = "manual"
        self.assertFalse(self.simulate(32,32))
        self.rows[h.DANFOSS[self.zone]]["state"] = "schedule"
        self.assertFalse(self.simulate(60,33))
        self.assertFalse(self.simulate(150,61))
        self.assertEqual(self.house.morning.events[-1]["assessment"], "non_concluant")

    def test_frost_during_hot_water_cancels(self):
        self.pause()
        self.proof.update(ext_temp=-2, hot_water_pump="on")
        self.assertFalse(self.simulate(32,32))
        self.proof.update(ext_temp=4, hot_water_pump="off")
        self.assertFalse(self.simulate(50,33))
        self.assertEqual(self.house.morning.events[-1]["cause"], "gel_ou_meteo_non_confirmee")

    def test_absence_during_pause_cancels(self):
        self.pause()
        self.rows[h.HOUSE_STATE]["state"] = "away"
        self.assertFalse(self.simulate(32,32))
        self.rows[h.HOUSE_STATE]["state"] = "at_home"
        self.assertFalse(self.simulate(50,33))
        self.assertEqual(self.house.morning.events[-1]["cause"], "absence_ou_mode_modifie")

    def test_expired_pause_does_not_repeat(self):
        self.pause()
        self.proof["hot_water_pump"] = "on"
        self.assertFalse(self.simulate(61,32))
        self.proof["hot_water_pump"] = "off"
        self.assertFalse(self.simulate(90,62))
        self.assertEqual(self.house.morning.events[-1]["cause"], "reprise_hors_delai")

    def test_restart_does_not_replay_paused_slot(self):
        self.pause()
        self.house = AutonomousReplay(self.path.parent, SCHEDULE, mornings={self.zone:self.samples})
        self.assertFalse(self.simulate(60,32))
        self.assertEqual(self.house.morning.events[-1]["cause"], "continuite_interrompue")
        self.assertFalse(self.house.backend.commands)

    def test_no_resumption_when_less_than_five_minutes_remain(self):
        self.pause(145)
        self.assertFalse(self.simulate(149,146))
        self.assertEqual(self.house.morning.events[-1]["cause"], "reprise_hors_delai")

    def test_target_reached_during_pause_cannot_restart(self):
        self.pause()
        self.room["current_temperature"] = 21.5
        self.assertFalse(self.simulate(32,32))
        self.room["current_temperature"] = 21.
        self.assertFalse(self.simulate(55,33))
        self.assertEqual(self.house.morning.events[-1]["reason"], "cible_atteinte")

    def test_deactivation_ends_paused_slot(self):
        self.pause()
        self.house.deactivate(self.last_tick)
        self.assertFalse(self.simulate(32,32))
        self.house.activate(self.last_tick)
        self.assertFalse(self.simulate(50,33))
        self.assertEqual(self.house.morning.events[-1]["cause"], "regulation_suspendue")

    def test_no_resumption_on_repeated_diematic_stamp(self):
        self.pause()
        deliver = self.deliver_flow
        def stale(now):
            deliver(now)
            if now > self.origin+33*60:
                at = self.origin+33*60
                self.rows[h.PROOF]["state"] = str(at)
                self.proof["read_at"] = at
        self.deliver_flow = stale
        self.assertFalse(self.simulate(35,32))
        self.deliver_flow = deliver
        self.assertTrue(self.simulate(36,36))
