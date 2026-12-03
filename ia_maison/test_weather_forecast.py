import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import app
import house_control
import inertia
import thermal
import weather_forecast as wx

# First of the two local 02:00 readings at the autumn time change.
NOW=dt.datetime(2026,10,25,0,0,tzinfo=dt.timezone.utc).timestamp()


def payload():
    values={"shortwave_radiation":100,"temperature_2m":8,"wind_speed_10m":10,"cloud_cover":40}
    return {"hourly":{"time":[int(NOW)+3600*i for i in range(90)],
                      **{field:[value]*90 for field,value in values.items()}},
            "hourly_units":{field:unit for field,(_,unit,_,_) in wx.FIELDS.items()}}


class ForecastCacheTest(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path=Path(directory.name)/"weather.json"
        self.acquire=Mock(return_value=payload())
        self.cache=wx.ForecastCache(self.path,app.atomic_json,self.acquire,lambda:NOW)

    def test_consumers_use_forecast_without_legacy_entities_and_at_dst(self):
        self.cache.refresh()
        rows={}
        self.cache.inject(rows,NOW)
        paris=ZoneInfo("Europe/Paris")
        first=dt.datetime.fromtimestamp(NOW,paris)
        second=dt.datetime.fromtimestamp(NOW+3600,paris)
        self.assertEqual((first.hour,second.hour,first.fold,second.fold),(2,2,0,1))
        for hours in (.5,1,3,6,24,72):
            self.assertEqual(inertia.weather(rows,NOW,NOW+hours*3600)["temp"],8)
        self.assertEqual(thermal.solar_context(rows)["forecast_kwh_m2"],{"6":.6,"24":2.4,"72":7.2})
        self.assertEqual(house_control.environment(rows,NOW)["ghi"],100)
        self.assertEqual(self.acquire.call_count,1)

    def test_restart_uses_persisted_cache_and_network_failure_does_not_refresh_age(self):
        self.cache.refresh()
        self.acquire.side_effect=TimeoutError
        restarted=wx.ForecastCache(self.path,app.atomic_json,self.acquire,lambda:NOW+3600)
        rows={}
        restarted.refresh()
        restarted.inject(rows,NOW+3600)
        self.assertEqual(rows[wx.ENTITY]["a"]["retrieved_at"],NOW)
        self.assertEqual(rows[wx.ENTITY]["a"]["error"],"acquisition_indisponible")
        restarted.inject(rows,NOW+wx.MAX_AGE+1)
        self.assertIsNone(inertia.weather(rows,NOW+wx.MAX_AGE+1,NOW+wx.MAX_AGE+2))

    def test_gap_does_not_produce_missing_instant_or_whole_horizon(self):
        data=payload()
        data["hourly"]["shortwave_radiation"][2]=None
        self.acquire.return_value=data
        self.cache.refresh()
        rows={}
        self.cache.inject(rows,NOW)
        self.assertIsNone(inertia.weather(rows,NOW,NOW+5400))
        self.assertEqual(thermal.solar_context(rows)["forecast_kwh_m2"],{})
        self.assertEqual(wx.solar_total(wx.decode(payload()),NOW+1800,NOW+3600),.05)

    def test_wrong_units_and_duplicate_times_fail(self):
        data=payload()
        data["hourly_units"]["wind_speed_10m"]="m/s"
        with self.assertRaises(ValueError):
            wx.decode(data)
        data=payload()
        data["hourly"]["time"][1]=data["hourly"]["time"][0]
        with self.assertRaises(ValueError):
            wx.decode(data)

    def test_future_retrieval_cannot_feed_historical_replay(self):
        self.cache.refresh()
        rows={}
        self.cache.inject(rows,NOW)
        self.assertIsNone(inertia.weather(rows,NOW-3600,NOW))
        self.assertEqual(json.loads(self.path.read_text())["retrieved_at"],NOW)

    def test_energy_comparison_uses_each_forecast_temperature(self):
        settings={"boiler_max":70}
        history=[{"hour":NOW-day*86400+i*3600,"settings":settings,"mean":{"outdoor":temp},
                  "fuel_l":fuel,"metric_coverage":{"fuel_l":1,"outdoor":1}}
                 for day in (1,2,3) for i,(temp,fuel) in enumerate(((4,2),(12,1)))]
        result=app.energy_forecast(2,NOW,settings,None,history,"fuel_l",temperatures=[4,12])
        self.assertEqual(result["estimate"],3)
        self.assertTrue(result["weather_forecast_used"])
        self.assertIsNone(app.energy_forecast(2,NOW,settings,None,history,"fuel_l")["estimate"])
