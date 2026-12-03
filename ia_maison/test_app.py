import gzip
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import app

class TestObservation(unittest.TestCase):
    def test_private_attributes_and_nonfinite(self):
        rows=app.clean([{"entity_id":"person.test","state":"home","attributes":{"latitude":45,"longitude":5}},
                        {"entity_id":"sensor.test","state":"nan","attributes":{"unit_of_measurement":"W"}},
                        {"entity_id":"camera.test","state":"idle"}],1700000000)
        self.assertEqual(rows["person.test"]["a"],{})
        self.assertIsNone(rows["sensor.test"]["s"])
        self.assertNotIn("camera.test",rows)
        self.assertIsNone(app.number("inf"))
    def test_unavailable_outdoor(self):
        self.assertEqual(app.features({"sensor.ext_temp":{"q":"unavailable","s":0}}),{})
    def test_archive_full_quota_preserves_existing_bytes(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            with patch("app.shutil.disk_usage",return_value=type("Disk",(),{"free":10*1024**3})()):
                app.archive(root,{"ts":1},1700000000)
                path=next(root.glob("obs-*.jsonl.gz"))
                before=path.read_bytes()
                self.assertEqual(app.archive(root,{"ts":2},1700000000,remaining_bytes=1),0)
                self.assertEqual(path.read_bytes(),before)

    def test_archive(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)
            with patch("app.shutil.disk_usage",return_value=type("Disk",(),{"free":10*1024**3})()):
                app.archive(p,{"ts":1},1700000000)
                app.archive(p,{"ts":2},1700000000)
            data=gzip.decompress(next(p.glob("*.gz")).read_bytes()).decode()
            self.assertEqual([json.loads(x)["ts"] for x in data.splitlines()],[1,2])
            app.atomic_json(p/"model.json",{"schema":1,"rooms":{}})
            self.assertEqual(app.load_model(p/"model.json"),{})
    def test_learning_and_gap(self):
        l=app.Learner()
        rows={"sensor.zone_c_heating_slope":{"s":1.8},"sensor.trial_valve_band":{"s":14}}
        with patch("app.features",return_value={"climate.test":(20,21,[1,0,0,0,0,0])}):
            for i in range(31):
                l.observe(1000+60*i,rows)
        self.assertEqual(l.rooms["climate.test"]["n"],1)
        with patch("app.features",return_value={"climate.test":(21,21,[1,0,0,0,0,0])}):
            l.observe(10000,rows)
        self.assertEqual(l.rooms["climate.test"]["n"],1)
    def test_corrupt_model(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"model.json"
            p.write_text("{")
            self.assertEqual(app.load_model(p),{})

class TestHumanKnowledge(unittest.TestCase):
    def test_annotations_and_events(self):
        current={"schema":1,"entities":{},"events":[]}
        catalog={"sensor.temp":{"quality":"unsupported_state"}}
        result=app.validate_knowledge({"kind":"entity","entity_id":"sensor.temp","role":"chauffage","note":"Consigne"},catalog,current,"2026-11-27")
        self.assertEqual(result["entities"]["sensor.temp"]["note"],"Consigne")
        self.assertEqual(current["entities"],{})
        result=app.validate_knowledge({"kind":"event","category":"rideaux","note":"Fermés"},catalog,result,"2026-11-27")
        self.assertEqual(len(result["events"]),1)
        event_id=result["events"][0]["id"]
        result=app.validate_knowledge({"kind":"remove_event","id":event_id},catalog,result,"2026-11-27")
        self.assertEqual(result["events"],[])
        result=app.validate_knowledge({"kind":"remove","entity_id":"sensor.temp"},catalog,result,"2026-11-27")
        self.assertEqual(result["entities"],{})
    def test_reject_invalid(self):
        current={"schema":1,"entities":{},"events":[]}
        with self.assertRaises(ValueError):
            app.validate_knowledge({"kind":"entity","entity_id":"person.test","role":"presence"}, {"person.test":{}},current,"now")
        with self.assertRaises(ValueError):
            app.validate_knowledge({"kind":"event","category":"rideaux","note":" "},{},current,"now")
        with self.assertRaises(ValueError):
            app.validate_knowledge({"kind":"entity","entity_id":"sensor.test","role":"bad"},{"sensor.test":{}},current,"now")
    def test_persistence_and_corruption(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"human_knowledge.json"
            self.assertEqual(app.load_knowledge(p),{"schema":1,"entities":{},"events":[]})
            app.atomic_json(p,{"schema":1,"entities":{"sensor.temp":{"role":"chauffage","note":"Consigne"}},"events":[]})
            self.assertEqual(app.load_knowledge(p)["entities"]["sensor.temp"]["role"],"chauffage")
            p.write_text("{")
            self.assertIsNone(app.load_knowledge(p))
            self.assertEqual(p.read_text(),"{")

class TestSuggestions(unittest.TestCase):
    def test_specific_and_ambiguous(self):
        self.assertEqual(app.suggest_role("binary_sensor.chambre_frost_protection",{"a":{}})["role"],"chauffage")
        self.assertEqual(app.suggest_role("cover.salon_tv",{"a":{}})["role"],"ouvrants")
        self.assertEqual(app.suggest_role("sensor.unknown_power",{"a":{"unit_of_measurement":"W"}})["role"],"energie")
        self.assertIsNone(app.suggest_role("sensor.trial_vario_306_raw",{"a":{}}))
    def test_quality_unchanged(self):
        cat=app.make_catalog({"cover.test":{"q":"unknown","s":None,"age":1,"a":{}}})
        self.assertEqual(cat["cover.test"]["quality"],"unknown")
        self.assertEqual(cat["cover.test"]["suggestion"]["role"],"ouvrants")


class TestSettingsJournal(unittest.TestCase):
    @staticmethod
    def rows(v, pump="off", burner="off"):
        def row(x):
            return {"s":x,"q":"ok","age":0,"a":{}}
        return {"sensor.boiler_max_temp":row(v),"sensor.boiler_temp":row(70),
                "sensor.ext_temp":row(5),"sensor.hot_water_temp":row(50),
                "binary_sensor.hot_water_pump":row(pump),
                "binary_sensor.burner_stage1_command":row(burner),
                "sensor.chauffe_eau_puissance":row(0)}

    def test_change_missing_and_restart(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"journal.json"
            j=app.SettingsJournal(p)
            self.assertFalse(j.observe(1000,self.rows(75)))
            self.assertFalse(j.observe(1060,{}))
            self.assertTrue(j.observe(1120,self.rows(70)))
            self.assertFalse(j.observe(1180,self.rows(70)))
            j.checkpoint(1180)
            k=app.SettingsJournal(p)
            self.assertFalse(k.observe(1180,self.rows(70)))
            self.assertFalse(k.observe(1240,self.rows(70)))
            self.assertEqual(len(k.data["events"]),1)
            e=k.data["events"][0]
            self.assertEqual((e["old"],e["new"],e["observed_at"]),(75,70,1120))
            self.assertFalse(e["uncertain_timing"])
            self.assertEqual(len(k.data["samples"]),5)

    def test_archive_backfill_and_deduplication(self):
        import time
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)
            now=time.time()
            for offset,v in [(-120,75),(-60,70)]:
                with patch("app.shutil.disk_usage",return_value=type("Disk",(),{"free":10*1024**3})()):
                    app.archive(p,{"ts":now+offset,"entities":self.rows(v)},now+offset)
            j=app.SettingsJournal(p/"journal.json")
            j.backfill(p,now)
            self.assertEqual(len(j.data["events"]),1)
            self.assertEqual(j.data["events"][0]["source"],"archive")
            j.checkpoint(now)
            k=app.SettingsJournal(p/"journal.json")
            k.backfill(p,now+60)
            self.assertEqual(len(k.data["events"]),1)
            self.assertEqual(len(k.data["samples"]),2)

    def test_coverage_cycles_and_missing_power(self):
        rows=[{"t":1000,"burner1":0,"ecs_pump":0,"ecs":40},
              {"t":1060,"burner1":1,"ecs_pump":1,"ecs":41},
              {"t":1120,"burner1":1,"ecs_pump":1,"ecs":50},
              {"t":1180,"burner1":0,"ecs_pump":0,"ecs":55},
              {"t":2000,"burner1":1,"ecs_pump":1,"ecs":40}]
        m=app.journal_summary(rows,1000,2060)
        self.assertEqual(m["burner1_starts_observed"],1)
        self.assertEqual(m["burner1_minutes_estimated"],2)
        self.assertEqual(m["ecs_completed_cycles"][0]["minutes"],2)
        self.assertIsNone(m["ecs_electric_kwh_estimated"])
        self.assertLess(m["coverage"],20)

    def test_completed_comparison_survives_restart(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"j.json"
            j=app.SettingsJournal(p)
            for i in range(721):
                j.observe(1000+i*60,self.rows(75 if i<360 else 70))
            j.checkpoint(1000+720*60)
            k=app.SettingsJournal(p)
            e=k.data["events"][0]
            result=e["reports"]["6"]
            self.assertEqual(result["status"],"complete_window")
            self.assertTrue(result["comparable_coverage"])
            self.assertFalse(result["causal"])
            self.assertEqual(k.view(1000+720*60)["event_count"],1)

    def test_corrupt_journal_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"j.json"
            p.write_text("{")
            j=app.SettingsJournal(p)
            self.assertEqual(j.error,"journal_unreadable")
            j.checkpoint(1000)
            self.assertEqual(p.read_text(),"{")


class TestEnergyObserver(unittest.TestCase):
    @staticmethod
    def rows(fuel, maximum=75, power=1200):
        def r(v):
            return {"s":v,"q":"ok","age":0,"a":{}}
        return {"sensor.boiler_max_temp":r(maximum),
                "sensor.zone_c_heating_slope":r(1.8),
                "sensor.trial_valve_band":r(14),
                "number.hot_water_temp_day":r(55),
                "number.hot_water_temp_night":r(55),
                "sensor.fioul_suivi_fin_total":r(fuel),
                "sensor.ecojoko_consommation_temps_reel":r(power),
                "sensor.chauffe_eau_puissance":r(0),
                "sensor.ext_temp":r(5),
                "sensor.hot_water_temp":r(55),
                "sensor.boiler_temp":r(72),
                "binary_sensor.hot_water_pump":r("off"),
                "binary_sensor.burner_stage1_command":r("on"),
                "binary_sensor.burner_stage2_command":r("off"),
                "sun.sun":{"q":"ok","a":{"elevation":10}},
                "weather.forecast_maison":{"q":"ok","a":{"cloud_coverage":20}},
                "climate.test":{"q":"ok","a":{"temperature":21,"current_temperature":20.8,"hvac_action":"heating"}}}

    def test_hourly_balance_and_restart(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"energy.json"
            j=app.EnergyObserver(p)
            for i in range(61):
                j.observe(3600+60*i,self.rows(10+i/60))
            j.checkpoint(7200)
            k=app.EnergyObserver(p)
            v=k.view(7200)
            self.assertEqual(v["hour_records"],1)
            self.assertAlmostEqual(v["balances"]["6"]["fuel_l"],1,places=4)
            self.assertAlmostEqual(v["balances"]["6"]["electric_kwh"],1.2,places=4)
            self.assertAlmostEqual(v["balances"]["6"]["fuel_l_coverage"],1/6,places=3)
            self.assertIsNone(v["conditional_forecasts"]["6"]["fuel_l"]["estimate"])
            self.assertFalse(k.observe(7200,self.rows(11)))

    def test_reset_and_gap_excluded(self):
        with tempfile.TemporaryDirectory() as d:
            j=app.EnergyObserver(Path(d)/"e.json")
            j.observe(3600,self.rows(10))
            j.observe(3660,self.rows(10.05))
            j.observe(3720,self.rows(0))
            j.observe(4320,self.rows(1))
            h=app.energy_hour_view(j.data["hours"]["3600"])
            self.assertAlmostEqual(h["fuel_l"],.05)
            self.assertAlmostEqual(h["metric_coverage"]["fuel_l"],1/60,places=4)
            self.assertLess(h["coverage"],.04)

    def test_configuration_change_marks_hour(self):
        with tempfile.TemporaryDirectory() as d:
            j=app.EnergyObserver(Path(d)/"e.json")
            j.observe(3600,self.rows(10,75))
            j.observe(3660,self.rows(10.05,70))
            self.assertIsNone(app.energy_hour_view(j.data["hours"]["3600"])["settings"])

    def test_forecast_requires_comparable_history(self):
        settings={"sensor.boiler_max_temp":70}
        history=[{"hour":day*86400+3600,"settings":settings,"mean":{"outdoor":5},
                  "fuel_l":1.2,"metric_coverage":{"fuel_l":1,"outdoor":1}}
                 for day in range(3)]
        v=app.energy_forecast(1,3*86400+3600,settings,5,history,"fuel_l")
        self.assertAlmostEqual(v["estimate"],1.2)
        self.assertFalse(v["validated"])
        self.assertIsNone(app.energy_forecast(1,3*86400+3600,settings,-5,history,"fuel_l")["estimate"])

    def test_energy_corrupt_file_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"e.json"
            p.write_text("{")
            j=app.EnergyObserver(p)
            j.checkpoint(1000)
            self.assertEqual(j.error,"energy_unreadable")
            self.assertEqual(p.read_text(),"{")


class TestExperimentAdviser(unittest.TestCase):
    def test_marker_required(self):
        from types import SimpleNamespace
        result=app.experiment_view(SimpleNamespace(error=None),{},1700000000,{}, {})
        self.assertEqual(result["stage"],"awaiting_maintenance_marker")
        self.assertFalse(result["control"])
    def test_matched_trial_excludes_ecs_and_prior_maintenance(self):
        from types import SimpleNamespace
        base=1700006400
        base=base//86400*86400
        cfg={k:1.8 if k=="sensor.zone_c_heating_slope" else 50 if k.startswith("number.") else 70 if k=="sensor.boiler_max_temp" else 14 for k in app.EXPERIMENT_REQUIRED}
        other=dict(cfg, **{"sensor.zone_c_heating_slope":1.6})
        hours={}
        def hour(t,settings,fuel,ecs=0,deficit=.1):
            h=app.new_energy_hour(t,settings)
            h["coverage"]=3600
            for k,v in {"outdoor":5,"solar":0,"target":21,"comfort":deficit,"ecs_pump":ecs,"ecs_electric_on":0}.items():
                h["sums"][k]=v*3600
                h["seconds"][k]=3600
            h["sums"]["fuel_l"]=fuel
            h["seconds"]["fuel_l"]=3600
            hours[str(t)]=h
        for day in range(3):
            for n in range(8):
                hour(base+day*86400+n*3600,cfg,2)
                hour(base+(day+3)*86400+n*3600,other,1.8)
        hour(base+6*86400,cfg,2,ecs=1)
        hour(base-86400,cfg,2)
        energy=SimpleNamespace(error=None,data={"prev":{"settings":cfg},"hours":hours})
        knowledge={"events":[{"category":"maintenance","at":app.dt.datetime.fromtimestamp(base,app.dt.timezone.utc).isoformat()}]}
        out=app.experiment_view(energy,knowledge,base+7*86400,{}, {})
        self.assertEqual(out["baseline_hours"],24)
        self.assertEqual(out["eligible_hours"],48)
        self.assertEqual(out["stage"],"candidate_review")
        self.assertEqual(out["recommendation"]["matched_hours"],24)
        self.assertAlmostEqual(out["recommendation"]["fuel_saving_fraction"],.1)
        self.assertFalse(out["control"])
        for h in hours.values():
            if h["settings"]==other:
                h["sums"]["comfort"]=.8*3600
        out=app.experiment_view(energy,knowledge,base+7*86400,{}, {})
        self.assertIsNone(out["recommendation"])
        self.assertEqual(out["pairs"][0]["status"],"comfort_gate_failed")



class TestAutonomousDiagnosis(unittest.TestCase):
    def test_evidence_and_missing_data(self):
        from types import SimpleNamespace
        start=1700000000
        seq=[]
        def add(n,x,rate,pump,electric):
            for i in range(n):
                seq.append({"t":start+len(seq)*60,"ecs":x+i*rate/60,
                            "ecs_pump":pump,"ecs_electric_on":electric,
                            "ecs_watts":2400 if electric else 0,"burner1":0})
        add(26,35,20,1,0)
        add(31,48,3,1,0)
        add(30,50,8,0,1)
        now=seq[-1]["t"]
        j=SimpleNamespace(error=None,data={"samples":seq})
        d=app.diagnostic_view(j,now,{}, {}, {})
        self.assertFalse(d["control"])
        self.assertIn("ecs_transfer_slowdown",[f["id"] for f in d["findings"]])
        self.assertIn("advanced_model_inputs",[f["id"] for f in d["findings"]])
        self.assertAlmostEqual(d["ecs_rates"]["primary_35_45"]["c_per_hour"],20)
        self.assertAlmostEqual(d["ecs_rates"]["primary_48_50"]["c_per_hour"],3)
        self.assertAlmostEqual(d["ecs_rates"]["electric_50_55"]["c_per_hour"],8)
    def test_no_inference_from_empty_journal(self):
        from types import SimpleNamespace
        d=app.diagnostic_view(SimpleNamespace(error=None,data={"samples":[]}),1700000000,{}, {}, {})
        self.assertIsNone(d["ecs_rates"]["primary_35_45"]["c_per_hour"])
        self.assertNotIn("ecs_transfer_slowdown",[f["id"] for f in d["findings"]])
        self.assertFalse(d["control"])


class TestSourceFreshness(unittest.TestCase):
    def test_stable_pump_and_temperature(self):
        now=1700000000
        rows={app.DIEMATIC_PROOF:{"q":"ok","s":now-20,"a":{"read_at":now-20,"zone_c_pump":"on","ext_temp":4.6}},
              "binary_sensor.zone_c_pump":{"q":"ok","s":"on","age":10800},
              "sensor.ext_temp":{"q":"ok","s":4.6,"age":7200}}
        self.assertEqual(app.confirm_diematic(rows,now)["confirmed"],2)
        self.assertEqual(rows["binary_sensor.zone_c_pump"]["reported_age"],10800)
        self.assertEqual(rows["binary_sensor.zone_c_pump"]["age"],20)
        self.assertEqual(app.value(rows,"sensor.ext_temp",-40,55,1800),4.6)
        self.assertIsNotNone(app.thermal.fresh(rows,"binary_sensor.zone_c_pump",1800))
    def test_old_or_conflicting_proof(self):
        now=1700000000
        for stamp,val,quality,report in ((now-181,"on","ok",5),(now-20,"off","ok",5000),(now-20,"on","unavailable",5)):
            rows={app.DIEMATIC_PROOF:{"q":quality,"s":stamp,"a":{"read_at":stamp,"zone_c_pump":val}},
                  "binary_sensor.zone_c_pump":{"q":"ok","s":"on","age":report}}
            app.confirm_diematic(rows,now)
            self.assertIsNone(app.journal_flag(rows,"binary_sensor.zone_c_pump"))
    def test_newer_transition(self):
        now=1700000000
        rows={app.DIEMATIC_PROOF:{"q":"ok","s":now-40,"a":{"read_at":now-40,"zone_c_pump":"on"}},
              "binary_sensor.zone_c_pump":{"q":"ok","s":"off","age":3}}
        app.confirm_diematic(rows,now)
        self.assertEqual(app.journal_flag(rows,"binary_sensor.zone_c_pump"),0)
        self.assertEqual(rows["binary_sensor.zone_c_pump"]["age"],3)
    def test_clean_imports_numeric_proof_attributes(self):
        now=1700000000
        stamp=app.dt.datetime.fromtimestamp(now-20,app.dt.timezone.utc).isoformat()
        old=app.dt.datetime.fromtimestamp(now-7200,app.dt.timezone.utc).isoformat()
        rows=app.clean([{"entity_id":app.DIEMATIC_PROOF,"state":str(now-20),"last_reported":stamp,
                         "attributes":{"read_at":now-20,"zone_c_pump":"on"}},
                        {"entity_id":"binary_sensor.zone_c_pump","state":"on","last_reported":old,"attributes":{}}],now)
        self.assertEqual(rows["binary_sensor.zone_c_pump"]["age"],20)
        self.assertEqual(rows["binary_sensor.zone_c_pump"]["reported_age"],7200)


class TestHistoricalReplay(unittest.TestCase):
    def test_historical_inference_is_separate_and_never_overrides_invalid(self):
        rows={"sensor.ext_temp":{"q":"ok","s":4.6,"age":20},
              "sensor.boiler_temp":{"q":"ok","s":65,"age":10},
              "sensor.zone_c_departure_temp":{"q":"ok","s":52,"age":20},
              "binary_sensor.zone_c_pump":{"q":"ok","s":"on","age":10800},
              "binary_sensor.hot_water_pump":{"q":"unavailable","s":None,"age":10800}}
        strict,flag=app.replay_input(rows,1700000000,False)
        self.assertFalse(flag)
        self.assertEqual(strict["binary_sensor.zone_c_pump"]["q"],"old_report")
        inferred,flag=app.replay_input(rows,1700000000,True)
        self.assertTrue(flag)
        self.assertEqual(inferred["binary_sensor.zone_c_pump"]["age"],0)
        self.assertEqual(rows["binary_sensor.zone_c_pump"]["age"],10800)
        self.assertEqual(inferred["binary_sensor.hot_water_pump"]["q"],"unavailable")
        rows[app.DIEMATIC_PROOF]={"q":"unavailable"}
        out,flag=app.replay_input(rows,1700000000,True)
        self.assertFalse(flag)
        self.assertEqual(out["binary_sensor.zone_c_pump"]["age"],10800)
    def test_replay_chronology(self):
        c=app.ReplayCandidate({})
        c.observe(1700000000,{},False)
        c.observe(1699999999,{},False)
        c.observe(1700000000,{},False)
        c.observe(1700000060,{},False)
        self.assertEqual(c.report()["snapshots"],2)
        self.assertEqual(c.report()["base"]["evaluations"],0)
    def test_history_no_future_interpolation(self):
        t=1700000040
        stamp=app.dt.datetime.fromtimestamp(t+120,app.dt.timezone.utc).isoformat()
        events=[(t+120,{"entity_id":"sensor.test","state":"10","attributes":{},"last_updated":stamp})]
        rows=list(app.history_snapshots(events,t,t+360))
        self.assertNotIn("sensor.test",rows[0][1])
        self.assertEqual(rows[1][1]["sensor.test"]["s"],10)


class TestLongHorizon(unittest.TestCase):
    def test_forecast_is_scored_only_after_horizon_and_then_trained(self):
        m=app.LongHorizon()
        eid="climate.test"
        profiles={eid:{}}
        start=1700000000
        def step(i):
            temp=20+i*.005
            rows={eid:{"q":"ok","a":{"current_temperature":temp,"temperature":21}}}
            return m.observe(start+i*60,rows,profiles,{eid:(temp,21,[1.,0.,0.,0.,0.,0.])})
        with patch("app.thermal.thermal_features",return_value={}),patch("app.thermal.solar_context",return_value={}):
            first=step(0)[eid]["horizons"]
            self.assertEqual(first["1"]["prediction_c"],20)
            for i in range(1,60):step(i)
            self.assertEqual(m.summary()["1"]["evaluations"],0)
            out=step(60)[eid]["horizons"]
            self.assertEqual(out["1"]["samples"],1)
            self.assertAlmostEqual(out["1"]["mae"],.3)
            self.assertEqual(out["3"]["samples"],0)
            for i in range(61,361):step(i)
            self.assertGreater(m.summary()["3"]["evaluations"],0)
            self.assertEqual(m.summary()["6"]["evaluations"],1)
            self.assertGreater(m.summary()["1"]["evaluations"],m.summary()["1"]["nonoverlapping_room_windows"])
            seed=app.seed_long(m.rooms)
            self.assertGreaterEqual(seed[eid]["horizons"]["1"]["historical_n"],5)
            self.assertEqual(seed[eid]["horizons"]["1"]["n"],0)
    def test_data_gap_does_not_train_on_missing_interval(self):
        m=app.LongHorizon()
        eid="climate.test"
        rows={eid:{"q":"ok","a":{"current_temperature":20.,"temperature":21}}}
        with patch("app.thermal.thermal_features",return_value={}),patch("app.thermal.solar_context",return_value={}):
            m.observe(1700000000,rows,{eid:{}},{eid:(20.,21,[1.,0.,0.,0.,0.,0.])})
            m.observe(1700003600,rows,{eid:{}},{eid:(20.,21,[1.,0.,0.,0.,0.,0.])})
        self.assertEqual(m.summary()["1"]["evaluations"],0)
    def test_physical_setting_change_resets_old_forecasts(self):
        m=app.LongHorizon()
        eid="climate.test"
        with patch("app.thermal.thermal_features",return_value={}),patch("app.thermal.solar_context",return_value={}):
            for i in range(61):
                rows={eid:{"q":"ok","a":{"current_temperature":20.,"temperature":21}},
                      "sensor.zone_c_heating_slope":{"q":"ok","s":1.8 if i<30 else 1.6}}
                m.observe(1700000000+i*60,rows,{eid:{}},{eid:(20.,21,[1.,0.,0.,0.,0.,0.])})
        self.assertEqual(m.summary()["1"]["evaluations"],0)


class TestInertia(unittest.TestCase):
    def test_weekly_program_and_manual_override(self):
        from inertia import target,DAYS,MODE,STATE
        from datetime import datetime
        from zoneinfo import ZoneInfo
        eid="climate.test"
        a={"temperature":21.5,"at_home_setpoint":21.5,"away_setpoint":19,
           "room_state":"Normal","schedule":{d:["06:00-22:00"] for d in DAYS}}
        rows={eid:{"q":"ok","s":"auto","a":a},MODE:{"s":"schedule"},STATE:{"s":"at_home"}}
        tz=ZoneInfo("Europe/Paris")
        self.assertEqual(target(rows,eid,datetime(2026,11,30,23,tzinfo=tz).timestamp()),(19,"weekly_danfoss"))
        self.assertEqual(target(rows,eid,datetime(2026,12,1,7,tzinfo=tz).timestamp()),(21.5,"weekly_danfoss"))
        rows[eid]["s"]="heat";a["temperature"]=16
        self.assertEqual(target(rows,eid,datetime(2026,12,1,7,tzinfo=tz).timestamp()),(16,"manual_assumed_constant"))
    def test_weather_issue_time(self):
        from inertia import weather,WX
        now=1700000000
        rows={WX:{"q":"ok","a":{"issued":now-600,"hourly":[{"t":now+3600,"temp":5,"ghi":0}]}}}
        self.assertEqual(weather(rows,now,now+3600)["temp"],5)
        rows[WX]["a"]["issued"]=now+3600
        self.assertIsNone(weather(rows,now,now+3600))
        rows[WX]["a"]["issued"]=now-10801
        self.assertIsNone(weather(rows,now,now+3600))
    def test_cooling_and_heating_response(self):
        from inertia import Inertia
        m=Inertia();eid="climate.test";start=1700000000
        with patch("inertia.thermal.solar_context",return_value={"elevation":-20}):
            for i in range(301):
                on=i>=150
                t=20-i*.005 if not on else 19.25+(i-150)*.005
                rows={eid:{"q":"ok","a":{"current_temperature":t,"hvac_action":"heating" if on else "idle"}},
                      "sensor.ext_temp":{"q":"ok","s":5,"age":1},
                      "sensor.zone_c_departure_temp":{"q":"ok","s":50,"age":1},
                      "binary_sensor.zone_c_pump":{"q":"ok","s":"on","age":1}}
                m.observe(start+i*60,rows,{eid:{}})
        report=m.report()[eid]
        self.assertGreaterEqual(report["phases"]["cooling"]["windows"],3)
        self.assertGreaterEqual(report["phases"]["heating"]["windows"],3)
        self.assertGreater(report["effective_time_constant_h"],0)
        self.assertFalse(report["validated"])


class TestHeatObserver(unittest.TestCase):
    def rows(self,flow=3,dep=50,ret=45,age=10):
        p="sensor.wilo_circuit_c_"
        values={p+"debit_estime":flow,p+"compteur_vie_module":100,
                p+"erreurs_consecutives":0,p+"code_defaut_wilo":0,
                p+"mode_regulation_brut":4,p+"consigne_bus_relative":64.5,
                "sensor.shellyplusuni_c88a7beb1558_temperature_2":dep,
                "sensor.shellyplusuni_c88a7beb1558_temperature":ret}
        return {k:{"s":v,"q":"ok","age":age,"a":{}} for k,v in values.items()}

    def test_persistent_kwh_and_gaps(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"heat.json"
            h=app.HeatObserver(p)
            t=1700000000
            h.observe(t,self.rows(),60)
            r=h.observe(t+60,self.rows(),60)
            self.assertAlmostEqual(r["instant"]["kw"],17.445,places=3)
            self.assertAlmostEqual(r["total_kwh"],17.445/60,places=4)
            self.assertAlmostEqual(r["coverage"],1)
            total=r["total_kwh"]
            r=h.observe(t+120,self.rows(age=500),60)
            self.assertFalse(r["instant"]["valid"])
            self.assertEqual(r["total_kwh"],total)
            h.observe(t+180,self.rows(),60)
            r=h.observe(t+600,self.rows(),60)
            self.assertEqual(r["total_kwh"],total)
            restarted=app.HeatObserver(p)
            r=restarted.observe(t+660,self.rows(),60)
            self.assertEqual(r["total_kwh"],total)
            r=restarted.observe(t+720,self.rows(),60)
            self.assertAlmostEqual(r["total_kwh"],2*17.445/60,places=4)
            for key in ("hours","days","months","years"):
                self.assertAlmostEqual(sum(x["kwh"] for x in restarted.data[key].values()),2*17.445/60)

    def test_negative_and_missing(self):
        with tempfile.TemporaryDirectory() as d:
            h=app.HeatObserver(Path(d)/"heat.json")
            r=h.observe(1700000000,self.rows(dep=40,ret=45),60)
            self.assertEqual(r["instant"]["kw"],0)
            self.assertLess(r["instant"]["signed_kw"],0)
            r=h.observe(1700000060,self.rows(dep=40,ret=45),60)
            self.assertEqual(r["negative_seconds"],60)
            self.assertEqual(r["total_kwh"],0)
            self.assertFalse(h.sample({})["valid"])

    def test_bad_archive_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"heat.json"
            p.write_text("{")
            h=app.HeatObserver(p)
            self.assertEqual(h.observe(1700000000,self.rows(),60)["status"],"error")
            self.assertEqual(p.read_text(),"{")


if __name__=="__main__":
    unittest.main()
