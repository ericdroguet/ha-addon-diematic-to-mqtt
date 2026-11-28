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

if __name__=="__main__":
    unittest.main()
