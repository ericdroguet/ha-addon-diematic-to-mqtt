import unittest
from datetime import datetime

import house_control as h
import weather_forecast as wx
from shadow_morning import estimate, mornings
from shadow_morning_weather import forecast
from shadow_autonomy import AutonomousReplay
from test_circuit_c import CircuitFixture, SCHEDULE, iso
from test_house_control import put


def cache(at, deadline, temp, ghi):
    return {wx.ENTITY:dict(q="ok", a=dict(retrieved_at=at, hourly={
        str(int(deadline)):dict(temp=temp, ghi=ghi),
        str(int(deadline+3600)):dict(temp=temp, ghi=900)}))}


class MorningWeatherTest(CircuitFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.origin = datetime(2026,12,5,4,30,tzinfo=h.PARIS).timestamp()
        self.deadline = self.origin+9000
        self.zone = next(e for e in h.DANFOSS if e != h.SALON)
        self.rows[SCHEDULE]["last_changed"] = iso(self.origin-3600)
        self.rows[SCHEDULE]["attributes"]["next_event"] = iso(self.origin+9*3600)
        self.room = self.rows[self.zone]["attributes"]
        self.room.update(current_temperature=21., temperature=19., away_setpoint=19.,
                         schedule={d:["07:00-22:00"] for d in h.DAYS})
        self.weather.update(sun=-10, ghi=0)
        self.samples = []
        for i,(temp,ghi,seconds) in enumerate([(10,0,7200)]*4+[(10,200,6000)]*3+[(-5,0,9000)]*3,1):
            t = self.deadline-i*86400
            self.samples.append(dict(start=t,scheduled=t,end=t+seconds,initial=21.,target=21.5,reduced=19.,
                                     weather=dict(issued=t-10800,deadline=t,outside=temp,ghi=ghi)))
        self.house = AutonomousReplay(self.path.parent,SCHEDULE,mornings={self.zone:self.samples})
        self.house.activate(self.origin)
        self.info = dict(next_at=self.deadline,remaining_s=9000,target=19.,next_target=21.5,temperature=21.)

    def plan(self, temp=10, ghi=200, rise=3600, warming=True):
        current = forecast(cache(self.origin,self.deadline,temp,ghi),self.origin,self.deadline)
        return estimate(self.samples,self.origin,self.info,current=current,
                        rising=self.origin+rise if rise else None,warming=warming)

    def test_temperature_and_bound(self):
        self.assertEqual(self.plan(-5,0)["lead_s"],9000)
        self.assertEqual(self.plan(10,0)["lead_s"],7200)
        self.assertEqual(self.plan(20,0)["lead_s"],7200)

    def test_delayed_only_with_history_and_indoor_trend(self):
        self.assertEqual(self.plan()["lead_s"],6300)
        self.assertEqual(self.plan(warming=False)["lead_s"],7200)
        self.samples.pop(6)
        self.assertEqual(self.plan()["lead_s"],7200)

    def test_late_unknown_sun_and_next_hour_excluded(self):
        for rise in (None,9000,12000):
            self.assertEqual(self.plan(rise=rise)["lead_s"],7200)
        self.assertEqual(self.plan(ghi=0)["weather"]["solar_s"],0)
        self.assertIsNone(forecast(cache(self.origin,self.deadline,10,200),
                                   self.origin,self.deadline+60)["ghi"])

    def test_reject_stale_future_or_damaged_cache(self):
        for at in (self.origin-10801,self.origin+1):
            self.assertIsNone(forecast(cache(at,self.deadline,10,200),self.origin,self.deadline))
        self.assertIsNone(forecast(cache(self.origin,self.deadline,99,200),self.origin,self.deadline))
        self.assertIsNone(forecast({},self.origin,self.deadline))

    def test_archive_uses_only_early_forecast(self):
        t = self.deadline
        def row(at,g,temp):
            return dict(last_updated=iso(at),state="auto",attributes=dict(current_temperature=temp,
                        temperature=g,room_state="Normal",hvac_action="heating",schedule_today=["07:00-22:00"]))
        events = [row(t-7200,19,21),row(t+120,21.5,21),row(t+7200,21.5,21.5)]
        archives = [(ts,cache(ts,t,v,0)) for ts,v in ((t-10800,8),(t-1800,14))]
        self.assertEqual(mornings(events,forecasts=archives)[0]["weather"]["outside"],8)
        self.assertNotIn("weather",mornings(events,forecasts=archives[1:])[0])

    def test_virtual_start_is_actually_shifted(self):
        put(self.rows,"sun.sun","below_horizon",self.origin,next_rising=iso(self.origin+4500))
        step = self.house.step
        self.house.step = lambda rows,clean,now,**kw: step(rows,cache(self.origin,self.deadline,10,200),now,**kw)
        for i in range(46):
            if i==25:
                self.room["current_temperature"]=21.1
            self.tick(i)
            self.assertIsNone(self.house.error)
            if i<45:
                self.assertFalse(self.house.morning.targets)
        self.assertEqual(self.house.morning.targets,{self.zone:21.5})
        self.assertFalse(self.house.backend.commands)

    def test_forecast_does_not_override_observed_frost(self):
        self.proof["ext_temp"] = -5
        step = self.house.step
        self.house.step = lambda rows,clean,now,**kw: step(rows,cache(self.origin,self.deadline,-5,0),now,**kw)
        for i in range(40):
            self.tick(i)
            self.assertFalse(self.house.morning.targets)
        self.assertEqual(self.house.explanation["morning"][self.zone]["lead_s"],9000)

    def test_no_use_of_later_forecast_in_history(self):
        self.samples[-1]["weather"]["issued"] = self.samples[-1]["start"]+1
        self.assertEqual(self.plan(-5,0)["lead_s"],7200)

    def test_cold_forecast_advances_virtual_start(self):
        step = self.house.step
        self.house.step = lambda rows,clean,now,**kw: step(rows,cache(self.origin,self.deadline,-5,0),now,**kw)
        for i in range(16):
            self.tick(i)
        self.assertEqual(self.house.morning.targets,{self.zone:21.5})
