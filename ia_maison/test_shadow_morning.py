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
