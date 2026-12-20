"""Non-dispatch, durability and failure boundaries of the packaged observer."""
from copy import deepcopy
from datetime import datetime
import json
from queue import Queue
from threading import Event
import unittest
from unittest.mock import patch

import house_control as h
import shadow_observation as obs
from shadow_autonomy import SimulatedBridge
from test_circuit_c import CircuitFixture, SCHEDULE, iso


class ObservationTest(CircuitFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.root = self.path.parent
        self.zone = next(e for e in h.DANFOSS if e != h.SALON)
        self.options = dict(v2_observation_enabled=True, chambre_valeric_danfoss=True,
                            circuit_c_schedule=SCHEDULE)
        self.enterContext(patch.object(self.house, "step", return_value=None))
        self.writes = [self.enterContext(patch.object(cls, method, side_effect=AssertionError(method)))
                       for cls in (h.Backend, SimulatedBridge) for method in ("write", "write_circuit")]
        self.writes.append(self.enterContext(patch.object(h.Coordinator, "_step", side_effect=AssertionError())))
        self.writes.append(self.enterContext(patch("socket.socket.connect", side_effect=AssertionError())))

    def tearDown(self):
        for write in self.writes:
            write.assert_not_called()
        self.assertFalse(self.actions)

    def comparison(self):
        comparison = obs.Comparison(self.root, SCHEDULE, {})
        self.addCleanup(comparison.close)
        return comparison

    def snapshot(self, minute):
        self.tick(minute)
        return obs.capture(self.last_tick, self.rows, {}, self.cycles, SCHEDULE, self.house)

    def test_expired_permit_kept_distinct_from_proposal_even_after_restart(self):
        self.house.data["supervised_circuit_trial"] = dict(state="expired")
        self.path.write_text(json.dumps(self.house.data))
        old = self.path.read_bytes()
        ledger = self.root / "offline-autonomy.json"
        ledger.write_text("invalid")
        comp = self.comparison()
        for minute in range(52):
            item = self.snapshot(minute)
            rows = deepcopy(self.rows)
            view = comp.observe(*item)
            self.assertEqual(self.rows, rows)
            self.assertEqual(view["observed_c"], 23.)
            self.assertEqual(view["live_permit"], "expired")
            self.assertFalse(view["control"])
            self.assertEqual(view["proposal"]["target"], 22.5 if minute >= 45 else None)
        self.assertEqual(view["evidence"]["cycles"], 5)
        self.assertIsNone(comp.engine.backend)
        with self.assertRaises(RuntimeError):
            comp.engine.step()
        self.assertNotIn(self.proof["zone_c_bridge"]["gate"], json.dumps(view))
        comp.close()
        comp = self.comparison()
        self.assertEqual(comp.db.execute("SELECT COUNT(*) FROM polls").fetchone()[0], 52)
        self.assertEqual(comp.db.execute("SELECT COUNT(*) FROM trials").fetchone()[0], 0)
        self.assertIsNone(comp.observe(*self.snapshot(52))["proposal"]["target"])
        self.assertEqual(self.path.read_bytes(), old)
        self.assertEqual(self.house.data, json.loads(old))
        self.assertEqual(ledger.read_text(), "invalid")

    def test_capture_is_detached_and_has_no_unrelated_rows(self):
        self.rows["sensor.unrelated"] = {"state":"unrelated"}
        item = self.snapshot(1)
        self.rows[self.zone]["attributes"].clear()
        self.house.data["phase"] = "active"
        self.assertTrue(item[1][self.zone]["attributes"])
        self.assertNotIn("sensor.unrelated", item[1])
        self.assertNotIn(h.SALON_PROBE, item[1])
        self.assertFalse(item[-1]["busy"])
        self.assertNotIn("synthetic-token", json.dumps(item))

    def test_danfoss_gap_and_requalification_in_observation(self):
        comp = self.comparison()
        for minute in range(76):
            self.tick(minute)
            for eid in h.DANFOSS:
                self.rows[eid]["last_reported"] = iso(self.origin+300*(minute//5))
            for cycle in self.cycles:
                cycle["electric_ecs_context"] = "unknown"
            if minute == 55:
                self.rows[self.zone].pop("last_reported")
                self.rows[self.zone]["last_updated"] = iso(self.last_tick)
            view = comp.observe(*obs.capture(self.last_tick,self.rows,{},self.cycles,SCHEDULE,self.house))
            if 55 <= minute <= 59:
                self.assertIn(self.zone, view["missing"])
            if minute == 60:
                self.assertEqual(view["evidence"]["fresh_remaining_s"], 900)
            self.assertEqual(view["proposal"]["target"], 22.5 if 45 <= minute < 55 or minute == 75 else None)
        self.assertEqual(view["evidence"]["unknown_s"], 360)

    def test_whole_poll_gap_requalifies_icon_and_keeps_only_valid_intervals(self):
        comp = self.comparison()
        for minute in range(50):
            before = comp.observe(*self.snapshot(minute))
        comp.interrupt()
        for minute in range(51,67):
            view = comp.observe(*self.snapshot(minute))
            if minute == 51:
                self.assertEqual(comp.engine.circuit_ambient["ambient_source_status"], "confirmee")
                self.assertEqual(view["proposal"]["reason"], "quinze_minutes_fraiches_requises")
                self.assertEqual(view["evidence"]["observed_s"], before["evidence"]["observed_s"])
                self.assertEqual(view["evidence"]["unknown_s"], 2*60)
                self.assertEqual(view["evidence"]["fresh_remaining_s"], 15*60)
            self.assertEqual(view["proposal"]["target"], 22.5 if minute == 66 else None)
        comp.interrupt()
        for minute in range(73,77):
            view = comp.observe(*self.snapshot(minute))
        self.assertLess(view["evidence"]["observed_s"], 5*60)
        self.assertIsNone(view["proposal"]["target"])

    def test_hold_explains_underheated_room_and_deduplicates_poll_history(self):
        comp = self.comparison()
        self.rows[h.SALON]["attributes"].update(current_temperature=21.4,hvac_action="heating")
        for minute in range(65):
            view = comp.observe(*self.snapshot(minute))
        self.assertEqual(view["proposal"]["lever"], "hold")
        self.assertIn("sous sa cible", view["message"])
        self.assertEqual(view["deficits"][h.SALON], dict(measured=21.4, target=21.5))
        self.assertGreaterEqual(len(view["changes"]), 2)
        self.assertLess(view["changes"][0]["at"], self.last_tick)
        self.assertLess(comp.db.execute("SELECT COUNT(*) FROM changes").fetchone()[0], 10)
        comp.close()
        resumed = self.comparison().observe(*self.snapshot(65))
        self.assertEqual(resumed["changes"][1], view["changes"][0])

    def test_no_proposal_when_suspended_or_during_a_real_action(self):
        comp = self.comparison()
        for minute in range(52):
            view = comp.observe(*self.snapshot(minute))
        self.assertEqual(view["proposal"]["target"], 22.5)
        self.house.stop_c = True
        self.assertEqual(comp.observe(*self.snapshot(52))["state"], "blocked")
        self.house.stop_c = False
        self.house.data["phase"] = "pending"
        self.assertNotIn("proposal", comp.observe(*self.snapshot(53)))
        self.house.data["phase"] = "idle"
        self.assertEqual(comp.observe(*self.snapshot(54))["state"], "waiting")
        self.proof["hot_water_pump"] = "on"
        view = comp.observe(*self.snapshot(55))
        self.assertIn("sanitaire", view["message"])
        self.proof["hot_water_pump"] = "off"
        self.rows[h.DAY]["state"] = "22.5"
        self.assertIsNone(comp.observe(*self.snapshot(56))["observed_c"])

    def test_finished_inconclusive_trial_is_recalled_across_restart(self):
        comp = self.comparison()
        for minute in range(10):
            comp.observe(*self.snapshot(minute))
        sample = comp.engine.reference.samples[-1]
        context = dict(sample[1][3], outside=sample[2])
        result = dict(previous_value=23, value=22.5, energy="non_concluant",
                      observation_at=self.origin-7200, comparison_ended_at=self.origin-60,
                      comparison_reason="couverture_energie_insuffisante", context=context)
        self.house.data["circuit_c"] = {"day":{"validated":result}}
        for minute in (10,11):
            comp.observe(*self.snapshot(minute))
        comp.close()
        self.house.data.pop("circuit_c")
        comp = self.comparison()
        self.assertEqual(comp.db.execute("SELECT COUNT(*) FROM trials").fetchone()[0], 1)
        for minute in range(12,25):
            view = comp.observe(*self.snapshot(minute))
        self.assertEqual(view["evidence"]["previous_energy"], "non_concluant")
        self.assertEqual(view["evidence"]["previous_reason"], result["comparison_reason"])

    def test_only_completed_observations_can_feed_morning_and_no_replay_after_restart(self):
        comp = self.comparison()
        self.origin = datetime(2026,12,5,4,30,tzinfo=h.PARIS).timestamp()
        self.rows[SCHEDULE]["last_changed"] = iso(self.origin-3600)
        self.rows[SCHEDULE]["attributes"]["next_event"] = iso(self.origin+9*3600)
        attrs = self.rows[self.zone]["attributes"]
        attrs.update(current_temperature=21., temperature=19., away_setpoint=19.,
                     schedule={d:["07:00-22:00"] for d in h.DAYS})
        self.weather.update(sun=-10, ghi=0)
        with comp.db:
            for i in range(1,4):
                at = self.origin-i*86400
                sample = dict(start=at, end=at+7200, target=21.5, reduced=19., initial=21.)
                comp.db.execute("INSERT INTO observed_mornings VALUES (?,?,?,?,?)",
                                (self.zone,str(i),at+7200,at,json.dumps(sample)))
        for minute in range(31):
            view = comp.observe(*self.snapshot(minute))
        self.assertEqual(view["virtual_targets"], {self.zone:21.5})
        self.proof["hot_water_pump"]="on"
        view = comp.observe(*self.snapshot(31))
        self.assertEqual(view["morning"][self.zone]["status"], "pause")
        self.assertFalse(view["virtual_targets"])
        self.proof["hot_water_pump"]="off"
        for minute in range(32,35):
            view = comp.observe(*self.snapshot(minute))
        self.assertEqual(view["virtual_targets"], {self.zone:21.5})
        comp.close()
        comp = self.comparison()
        for minute in range(35,65):
            view = comp.observe(*self.snapshot(minute))
            self.assertFalse(view["virtual_targets"])
        self.assertEqual(view["morning"][self.zone]["cause"], "creneau_deja_traite")
        self.assertEqual(comp.db.execute("SELECT COUNT(*) FROM observed_mornings").fetchone()[0],3)
        self.assertEqual(attrs["temperature"], 19.)

    def start_worker(self, **overrides):
        self.queue = Queue()
        cfg = dict(root=self.root, options=self.options, profiles={"rooms":{}}, interval=60,
                   publish=lambda v2_observation:self.queue.put(v2_observation),
                   adaptive_c=self.config, ambient_sources={h.SALON:h.SALON})
        worker = obs.start(**dict(cfg, **overrides))
        if worker:
            self.addCleanup(worker.close)
        return worker

    def test_secondary_exception_is_explicit_stable_and_explained(self):
        voters = [e for e in h.DANFOSS if e != h.SALON][:3]
        other = next(e for e in h.DANFOSS if e not in voters and e != h.SALON)
        for eid in voters:
            self.rows[eid]["attributes"].update(current_temperature=20.3, hvac_action="heating")
        self.proof.update(zone_c_target_temp=42., zone_c_departure_temp=42.)
        attrs = self.rows[other]["attributes"]
        attrs.update(temperature=19., at_home_setpoint=19., current_temperature=19.6)
        self.options.update(v2_secondary_rooms=[other])
        worker = self.start_worker()
        self.queue.get_nowait()
        for minute in range(52):
            self.tick(minute)
            worker.submit(self.last_tick,self.rows,{},self.cycles,self.house,True)
            view = self.queue.get(timeout=5)
            if minute < 15:
                self.assertNotIn(other, view["stable_idle"])
        self.assertIn(other, view["stable_idle"])
        self.assertNotIn(other, view["excess_veto"])
        self.assertEqual(view["proposal"]["target"],23.5)
        attrs.update(current_temperature=20.3)
        self.tick(52)
        worker.submit(self.last_tick,self.rows,{},self.cycles,self.house,True)
        view = self.queue.get(timeout=5)
        self.assertIn(other, view["excess_veto"])
        self.assertIsNone(view["proposal"]["target"])

    def test_explicit_option_and_compatible_sources_required(self):
        for options in ({}, {"v2_observation_enabled":"true"}, {"v2_observation_enabled":False}):
            self.assertIsNone(self.start_worker(options=options))
            self.assertTrue(self.queue.empty())
        for change in (dict(interval=300), dict(adaptive_c=None), dict(ambient_sources={}),
                       dict(options=dict(self.options, chambre_valeric_danfoss=False)),
                       dict(options=dict(self.options, v2_secondary_rooms=[h.SALON]))):
            self.assertIsNone(self.start_worker(**change))
            self.assertEqual(self.queue.get_nowait()["state"], "unavailable")
        self.assertFalse((self.root/"v2_observation").exists())

    def test_real_worker_recovers_after_missing_snapshot_and_io_failure(self):
        directory = self.root/"v2_observation"
        directory.write_text("occupied")
        worker = self.start_worker()
        self.assertEqual(self.queue.get_nowait()["state"], "waiting")
        def send(minute, valid=True):
            self.tick(minute)
            worker.submit(self.last_tick, self.rows, {}, self.cycles, self.house, valid)
            return self.queue.get(timeout=5)
        self.assertEqual(send(0)["state"],"unavailable")
        directory.unlink()
        self.assertEqual(send(1)["state"],"waiting")
        self.assertEqual(send(2, False)["state"],"unavailable")
        self.assertEqual(send(3)["observed_c"],23.)
        self.assertTrue((directory/"comparison.sqlite3").is_file())

    def test_delayed_worker_cannot_republish_after_a_failure(self):
        entered, release = Event(), Event()
        worker = self.start_worker()
        self.queue.get_nowait()
        def slow(*args):
            entered.set()
            release.wait(5)
            return {"state":"stale"}
        with patch.object(obs.Comparison, "observe", slow):
            self.tick(0)
            for i in range(3):
                worker.submit(self.last_tick, self.rows, {}, self.cycles, self.house, True)
                self.assertTrue(entered.wait(5))
            self.assertEqual(self.queue.get(timeout=2)["state"], "unavailable")
            release.set()
            worker.close()
            self.assertTrue(self.queue.empty())

    def check_cadence(self, seconds):
        comp = self.comparison()
        for minute in range(121):
            self.tick(minute)
            for eid in h.DANFOSS:
                self.rows[eid]["last_reported"] = iso(self.origin + minute*60//seconds*seconds)
            view = comp.observe(*obs.capture(self.last_tick,self.rows,{},self.cycles,SCHEDULE,self.house))
            self.assertEqual(view["proposal"]["target"], 22.5 if minute >= 45 else None)

    def test_steady_icon_305s(self):
        self.check_cadence(305)

    def test_steady_icon_306s(self):
        self.check_cadence(306)

    def test_steady_icon_310s(self):
        self.check_cadence(310)

    def test_steady_icon_318s(self):
        self.check_cadence(318)

    def test_reject_icon_jump(self):
        comp = self.comparison()
        for minute in range(52):
            view = comp.observe(*self.snapshot(minute))
        self.assertEqual(view["proposal"]["target"], 22.5)
        for minute in range(52, 58):
            item = self.snapshot(minute)
            item[1][h.SALON]["attributes"]["current_temperature"] = 13.6
            view = comp.observe(*item)
            self.assertNotEqual(view["proposal"]["target"], 22.5)
            self.assertEqual(comp.engine.circuit_ambient["ambient_source_status"], "variation_icon_a_confirmer")
        item = self.snapshot(58)
        item[1][h.SALON]["attributes"]["current_temperature"] = 13.6
        view = comp.observe(*item)
        self.assertEqual(comp.engine.circuit_ambient["ambient_source_status"], "confirmee")
        self.assertIsNone(view["proposal"]["target"])

    def test_icon_one_report_including_after_outage(self):
        comp = self.comparison()
        item = self.snapshot(0)
        first = deepcopy(item[1][h.SALON])
        view = comp.observe(*item)
        self.assertEqual(comp.engine.circuit_ambient["ambient_source_status"], "confirmee")
        self.assertIsNone(view["proposal"]["target"])
        for minute in range(1, 4):
            item = self.snapshot(minute)
            if minute == 1:
                item[1][h.SALON].pop("last_reported")
            if minute == 2:
                item[1][h.SALON] = first
            view = comp.observe(*item)
            self.assertIsNone(view["proposal"]["target"])
            self.assertEqual(comp.engine.circuit_ambient["ambient_source_status"],
                             {1:"source_ambiante_indisponible", 2:"nouveau_releve_icon_attendu",
                              3:"confirmee"}[minute])
        self.assertEqual(len(comp.engine.circuit_ambient_history), 1)
