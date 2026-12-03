import datetime as dt
import gzip
from http.client import HTTPResponse
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit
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

    def test_worker_retries_after_truncated_chunked_response(self):
        self.cache.refresh()
        original=self.path.read_bytes()
        time_now=NOW+wx.REFRESH_SECONDS
        self.cache.clock=lambda:time_now

        class Socket:
            def makefile(self, mode):
                return io.BytesIO(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\n{}")

        def truncated(url,timeout):
            response=HTTPResponse(Socket(),url=url)
            response.begin()
            return response

        def acquire():
            return wx.fetch(truncated) if await_next.call_count==0 else payload()

        def wait_until_retry(seconds):
            nonlocal time_now
            self.assertEqual(seconds,wx.REFRESH_SECONDS)
            if await_next.call_count==1:
                self.assertEqual(self.cache.error,"acquisition_indisponible")
                self.assertEqual(self.cache.snapshot[0],NOW)
                self.assertEqual(self.path.read_bytes(),original)
                time_now+=seconds
                return False
            return True

        await_next=Mock(side_effect=wait_until_retry)
        stop=Mock(wait=await_next)
        stop.is_set.return_value=False
        self.cache.acquire=acquire
        self.cache.run(stop)
        self.assertEqual(await_next.call_count,2)
        self.assertIsNone(self.cache.error)
        self.assertEqual(self.cache.snapshot[0],time_now)
        self.assertEqual(json.loads(self.path.read_text())["retrieved_at"],time_now)

    def test_missing_ghi_leaves_forecast_temperature_for_energy(self):
        data=payload()
        data["hourly"]["shortwave_radiation"][1]=None
        data["hourly"]["temperature_2m"][:3]=[8,10,12]
        self.acquire.return_value=data
        self.cache.refresh()
        rows={}
        self.cache.inject(rows,NOW)
        half_hour=inertia.weather(rows,NOW,NOW+1800)
        self.assertEqual((half_hour["temp"],half_hour["ghi"]),(9,None))
        hourly=inertia.weather(rows,NOW,NOW+3600)
        self.assertEqual((hourly["temp"],hourly["ghi"]),(10,None))
        self.assertEqual(thermal.solar_context(rows)["forecast_kwh_m2"],{})
        self.assertEqual(wx.solar_total(wx.decode(data),NOW+3600,NOW+5400),.05)
        self.assertIsNone(house_control.environment(rows,NOW)["ghi"])
        energy=self.energy_observer()
        forecast=energy.view(NOW,rows)["conditional_forecasts"]["6"]["fuel_l"]
        self.assertEqual(forecast["weather_source"],"open_meteo")
        self.assertAlmostEqual(forecast["estimate"],6)

    def energy_observer(self):
        energy=app.EnergyObserver(self.path.with_name("energy.json"))
        settings={"boiler_max":70}
        energy.data["prev"]={"settings":settings,"outdoor":20}
        for day in (1,2,3):
            for offset in range(6):
                start=NOW-day*86400+offset*3600
                hour=app.new_energy_hour(start,settings)
                hour.update(coverage=3600,sums={"outdoor":9*3600,"fuel_l":1},
                            seconds={"outdoor":3600,"fuel_l":3600})
                energy.data["hours"][str(start)]=hour
        return energy

    def test_missing_temperature_preserves_radiation_and_uses_energy_fallback(self):
        data=payload()
        data["hourly"]["temperature_2m"][1]=None
        self.acquire.return_value=data
        self.cache.refresh()
        rows={}
        self.cache.inject(rows,NOW)
        half_hour=inertia.weather(rows,NOW,NOW+1800)
        self.assertEqual((half_hour["temp"],half_hour["ghi"]),(None,100))
        self.assertEqual(thermal.solar_context(rows)["forecast_kwh_m2"]["6"],.6)
        forecast=self.energy_observer().view(NOW,rows)["conditional_forecasts"]["6"]["fuel_l"]
        self.assertEqual(forecast["weather_source"],"observed_constant")
        self.assertIsNone(forecast["estimate"])

    def test_wrong_units_and_duplicate_times_fail(self):
        data=payload()
        data["hourly_units"]["wind_speed_10m"]="m/s"
        sample=wx.decode(data)[NOW]
        self.assertIsNone(sample["wind"])
        self.assertEqual(sample["temp"],8)
        data=payload()
        data["hourly"]["time"][1]=data["hourly"]["time"][0]
        with self.assertRaises(ValueError):
            wx.decode(data)

    def test_request_has_explicit_time_units_and_five_day_window(self):
        body=json.dumps(payload()).encode()

        class Response:
            def __init__(self,url):
                self.url=url

            def __enter__(self):return self
            def __exit__(self,*args):return None
            def geturl(self):return self.url
            def read(self,size):
                return body[:size]

        def open_forecast(url,timeout):
            self.assertEqual(timeout,8)
            path=urlsplit(url)
            self.assertEqual((path.scheme,path.netloc,path.path),("https","api.open-meteo.com","/v1/forecast"))
            params=parse_qs(path.query)
            self.assertEqual(params["timezone"],["GMT"])
            self.assertEqual(params["timeformat"],["unixtime"])
            self.assertEqual(params["wind_speed_unit"],["kmh"])
            self.assertEqual(params["forecast_days"],["5"])
            self.assertNotIn("apikey",params)
            return Response(url)

        self.assertEqual(len(wx.decode(wx.fetch(open_forecast))),90)

    def test_half_hour_interpolates_temperature_but_keeps_ending_hour_ghi(self):
        data=payload()
        data["hourly"]["temperature_2m"][:2]=[4,10]
        data["hourly"]["shortwave_radiation"][:2]=[0,240]
        self.acquire.return_value=data
        self.cache.refresh()
        rows={}
        self.cache.inject(rows,NOW)
        for minutes in (1,30,59):
            with self.subTest(minutes=minutes):
                out=inertia.weather(rows,NOW,NOW+minutes*60)
                self.assertAlmostEqual(out["temp"],4+minutes/10)
                self.assertEqual((out["ghi"],out["ghi_hour_ending"]),(240,NOW+3600))

    def test_archives_store_one_series_per_hour_and_can_replay_it(self):
        self.cache.refresh()
        root=self.path.parent
        archive=wx.ArchiveForecasts()
        rows={}
        self.cache.inject(rows,NOW)
        with unittest.mock.patch("app.shutil.disk_usage") as disk:
            disk.return_value.free=10*1024**3
            for when in (NOW,NOW+60,NOW+3600):
                self.cache.inject(rows,when)
                self.assertGreater(app.archive(root,{"ts":when,"entities":rows},when,
                                               weather_archive=archive),0)
        paths=sorted(root.glob("obs-*.gz"))
        with gzip.open(paths[0],"rt") as file:
            first,next_row=(json.loads(line) for line in file)
        self.assertIn("hourly",first["entities"][wx.ENTITY]["a"])
        self.assertNotIn("hourly",next_row["entities"][wx.ENTITY]["a"])
        replay=wx.ArchiveForecasts()
        replay.restore(next_row["entities"],NOW+60)
        self.assertIsNone(inertia.weather(next_row["entities"],NOW+60,NOW+1800))
        replay.restore(first["entities"],NOW)
        replay.restore(next_row["entities"],NOW+60)
        self.assertEqual(inertia.weather(next_row["entities"],NOW+60,NOW+1800)["temp"],8)
        with gzip.open(paths[1],"rt") as file:
            self.assertIn("hourly",json.loads(file.readline())["entities"][wx.ENTITY]["a"])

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
