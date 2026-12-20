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

class Range(CircuitFixture,unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.proof["zone_c_bridge"].update(trial_guard_version=2,trial_guard={"state":"idle"},stop_durable=True)
        self.backend=pilot.ContinuousTransport("synthetic-token",self.open)
        self.backend.clear=lambda:True
        self.config=h.circuit_c.Settings(minimum=19.,maximum=24.,schedule=SCHEDULE)
        self.enterContext(patch.object(h.time,"time",side_effect=lambda:getattr(self,"last_tick",self.origin)))
        self.boot()

    def boot(self):
        self.house=pilot.ContinuousPilot(self.path,self.backend,True,adaptive_c=self.config,
            valeric_danfoss=True,circuit_c_ambient_sources={h.SALON:h.SALON})

    def test_down_and_restart(self):
        self.house.store(supervised_circuit_trial=dict(state="armed",armed_at=self.origin,arm_expires_at=self.origin+86400))
        for m in range(46): self.tick(m)
        self.assertIn("prior_unused_permit",self.house.data)
        self.assertFalse(self.house.supervised_trial_locked)
        self.assertEqual([x["target"] for x in self.actions],[225],str(self.house.last.get("adaptive_circuit")))
        self.apply_command()
        self.tick(46)
        self.boot()
        self.tick(47)
        self.assertEqual([x["target"] for x in self.actions],[225,230])
        self.apply_command()
        self.tick(48)
        self.assertEqual(self.house.data["phase"],"idle")
        self.boot()
        self.house.observe_trial_permit(self.origin+90000)
        self.assertFalse(self.house.supervised_trial_locked)

    def test_up(self):
        from test_boost_fixtures import cold
        for eid in list(h.DANFOSS)[:3]: cold(self.rows,eid)
        self.proof.update(zone_c_target_temp=42.,zone_c_departure_temp=42.)
        for m in range(46): self.tick(m)
        self.assertEqual([x["target"] for x in self.actions],[235],str(self.house.last.get("adaptive_circuit")))

    def test_guard_busy(self):
        self.proof["zone_c_bridge"]["trial_guard"]["state"]="active"
        for m in range(65): self.tick(m)
        self.assertFalse(self.actions)

    def test_transport(self):
        with patch.object(h.Backend,"write_circuit") as send:
            for a in range(185,250,5):
                for b in range(185,250,5):
                    p=dict(before=a,target=b,owner="b"*32,gate="c"*32,id="d"*32,expires=self.origin+90,regime="day")
                    if 190<=a<=240 and 190<=b<=240 and abs(a-b)==5:
                        self.backend.write_circuit("topic",p)
                    else:
                        with self.assertRaises(ValueError): self.backend.write_circuit("topic",p)
            self.assertEqual(send.call_count,20)

    def test_refuse_unowned_and_manual(self):
        self.proof["zone_c_day"]=22.5
        self.rows[h.DAY]["state"]="22.5"
        for m in range(65): self.tick(m)
        self.assertFalse(self.actions)

    def test_exact_options_and_no_dual_control(self):
        opts=dict(enabled=True,adaptive_19_24=True,trial=False,circuit_c_schedule=SCHEDULE,
                  profile_seed=json.dumps(dict(schema=1,rooms={e:{} for e in h.DANFOSS})))
        s=pilot.settings(opts,self.path.parent)
        self.assertEqual((s["circuit_c_minimum"],s["circuit_c_maximum"],s["circuit_c_supervised_trial"]),(19,24,"disabled"))
        with self.assertRaises(ValueError):
            pilot.settings(dict(opts,trial=True),self.path.parent)

    def test_parallel_ecs_with_stable_supply(self):
        for m in range(46):
            if m==44:
                self.proof["hot_water_pump"]="on"
                self.cycle_context="ecs_active"
            self.tick(m)
        self.assertEqual([x["target"] for x in self.actions],[225])
        self.apply_command()
        self.tick(46)
        self.assertEqual(self.house.data["phase"],"active")
        self.rows[h.SALON]["attributes"]["current_temperature"]=21.
        for m in range(47,64):
            self.tick(m)
            if len(self.actions)>1:
                break
        self.assertEqual([x["target"] for x in self.actions],[225,230])
        self.apply_command()
        self.tick(m+1)
        self.assertEqual(self.house.data["phase"],"idle")

    def test_short_pump_stop_pauses_valid_time(self):
        for m in range(55):
            self.proof.update(hot_water_pump="on" if 44<=m<51 else "off",
                              zone_c_pump="off" if 44<=m<51 else "on")
            if m>=44:
                self.cycle_context="ecs_active"
            d=self.tick(m)["decision"]["adaptive_circuit"]
            if m<54:
                self.assertFalse(self.actions)
        self.assertEqual((d["reference_valid_s"],d["reference_unknown_s"]),(2700,540))
        self.assertEqual([x["target"] for x in self.actions],[225])

    def test_skipped_poll_is_unknown(self):
        for m in range(48):
            if m!=44:
                d=self.tick(m)["decision"]["adaptive_circuit"]
            if m<47:
                self.assertFalse(self.actions)
        self.assertEqual(d["reference_unknown_s"],120)
        self.assertEqual([x["target"] for x in self.actions],[225])

    def test_long_shutdown_rebuilds(self):
        for m in range(70):
            self.proof["zone_c_pump"]="off" if 44<=m<64 else "on"
            d=self.tick(m)["decision"]["adaptive_circuit"]
        self.assertLess(d["reference_valid_s"],360)
        self.assertFalse(self.actions)

    def test_hot_water_with_departure_error_blocks(self):
        self.proof.update(zone_c_departure_temp=44.5,zone_c_target_temp=49.8)
        self.proof["hot_water_pump"]="on"
        for m in range(65): self.tick(m)
        self.assertFalse(self.actions)

    def test_no_expiry(self):
        self.house.store(supervised_circuit_trial=dict(state="expired",armed_at=self.origin-90000,arm_expires_at=self.origin-3600))
        for m in range(46): self.tick(m)
        self.assertEqual([x["target"] for x in self.actions],[225])

    def test_unknown_trial_never_converted(self):
        self.house.store(supervised_circuit_trial=dict(state="uncertain",id="e"*32))
        for m in range(60): self.tick(m)
        self.assertTrue(self.house.supervised_trial_locked)
        self.assertFalse(self.actions)

    def test_one_icon_report_is_not_proof_of_persistent_cold(self):
        row = self.rows[h.SALON]
        row["attributes"].update(current_temperature=20.8, hvac_action="heating")
        self.tick(0)
        first = self.house.circuit_ambient
        self.assertEqual(first["ambient_source_status"], "confirmee")
        self.assertFalse(first["icon_deficit_confirmed"])
        same = self.house.observe_circuit_ambient(self.rows, self.origin+360)
        self.assertFalse(same["icon_deficit_confirmed"])
        self.assertEqual(len(self.house.circuit_ambient_history), 1)
        row["last_reported"] = iso(self.origin+361)
        self.assertTrue(self.house.observe_circuit_ambient(self.rows, self.origin+361)["icon_deficit_confirmed"])
        self.assertEqual(self.actions, [])

    def test_icon_reject_conflict_cache_stale_future_and_recover_with_one_report(self):
        self.tick(0)
        row = self.rows[h.SALON]
        observe = self.house.observe_circuit_ambient
        row["attributes"]["current_temperature"] += .1
        self.assertEqual(observe(self.rows,self.origin+1)["ambient_source_status"], "rapport_ambiant_incoherent")
        self.assertEqual(observe(self.rows,self.origin+2)["ambient_source_status"], "nouveau_releve_icon_attendu")
        row["last_reported"] = iso(self.origin+3)
        self.assertEqual(observe(self.rows,self.origin+3)["ambient_source_status"], "confirmee")
        self.assertEqual(observe(self.rows,self.origin+904)["ambient_source_status"], "source_ambiante_indisponible")
        row["last_reported"] = iso(self.origin+906)
        self.assertEqual(observe(self.rows,self.origin+905)["ambient_source_status"], "source_ambiante_indisponible")
        self.assertEqual(self.actions, [])

    def test_icon_final_reread_disagreement_vetoes_step(self):
        from copy import deepcopy
        for m in range(45):
            self.tick(m)
        self.assertEqual(self.actions, [])
        original = self.house.step
        def conflict():
            rows = deepcopy(self.rows)
            rows[h.SALON]["attributes"]["current_temperature"] += .1
            return rows
        reread = Mock(side_effect=conflict)
        with patch.object(self.house, "step", side_effect=lambda *a, **kw: original(*a,reread=reread,**kw)):
            self.tick(45)
        self.assertTrue(reread.called)
        self.assertEqual(self.actions, [])
        self.assertEqual(self.house.circuit_ambient["ambient_source_status"], "rapport_ambiant_incoherent")

    def test_electric_tank_unreported_does_not_veto_real_controller_path(self):
        for m in range(46):
            for cycle in self.cycles:
                cycle["electric_ecs_context"] = "unknown"
            self.tick(m)
        self.assertEqual([x["target"] for x in self.actions], [225])
        self.apply_command()
        self.tick(46)
        self.assertEqual(self.house.data["phase"], "active")

    def test_journal_shows_time_without_counting_missing_icon(self):
        import heating_journal, heating_local_decision, heating_dashboard_ui
        for m in range(46):
            self.rows[h.SALON]["state"]="unavailable" if m==44 else "auto"
            self.tick(m)
        self.assertFalse(self.actions)
        event={"at":self.last_tick}
        heating_local_decision.enrich(event,self.house.last,self.house.data,enabled=True,adaptive_enabled=True)
        view=heating_dashboard_ui._decision(heating_journal._decision(event["decision"],self.last_tick))
        self.assertIn("Durée validée · 43 min",view)
        self.assertIn("Durée inconnue · 2 min",view)
        self.tick(46)
        self.tick(47)
        self.assertEqual([x["target"] for x in self.actions],[225])

    def test_manual_change_during_pause_is_not_overwritten(self):
        for m in range(60):
            self.proof["zone_c_pump"]="off" if 44<=m<51 else "on"
            if m==48:
                self.proof["zone_c_day"]=22.
                self.rows[h.DAY]["state"]="22.0"
            self.tick(m)
        self.assertFalse(self.actions)
        self.assertEqual(self.house.last["adaptive_circuit"]["reason"],"consigne_externe_ou_preuve_circuit_perdue")

    def test_local_danfoss_parallel_ecs_with_flow(self):
        self.backend.write=Mock(return_value=None)
        zone=next(e for e in h.DANFOSS if e!=h.SALON and e in self.rows)
        self.rows[zone]["attributes"].update(current_temperature=20.6,hvac_action="heating")
        self.proof["hot_water_pump"]="on"
        for m in range(25):
            self.tick(m)
            if self.backend.write.called:
                break
        self.backend.write.assert_called_once_with(zone,22.,21.5)
        self.assertFalse(self.actions)

    def test_five_minute_publications_four_stops(self):
        from test_circuit_c import advance, iso
        def thermostat_clock(rows,now):
            advance(rows,now)
            for eid in h.DANFOSS:
                rows[eid]["last_reported"]=iso(now-(now-self.origin)%300)
        with patch("test_circuit_c.advance",side_effect=thermostat_clock):
            for m in range(100):
                stopped=any(start<=m<end for start,end in ((4,11),(22,27),(39,44),(57,62)))
                self.proof.update(hot_water_pump="on" if 4<=m<62 else "off",
                                  zone_c_pump="off" if stopped else "on")
                self.cycle_context="ecs_active" if m<=70 else "heating_only"
                d=self.tick(m)["decision"]["adaptive_circuit"]
                if self.actions:
                    break
            self.assertEqual(m,99)
            self.assertFalse(self.actions)
            self.assertGreaterEqual(d["reference_valid_s"],3600)
            self.assertEqual(d["reference_unknown_s"],1800)
            self.tick(100)
            self.assertEqual([x["target"] for x in self.actions],[225])
