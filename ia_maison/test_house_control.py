import copy
from contextlib import contextmanager
import datetime as dt
import gzip
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
import house_control as h

T=dt.datetime(2026,12,3,12,tzinfo=h.PARIS).timestamp()
F=dt.timezone.utc
FLOW_SESSION = "aaaaaaaa000040008000000000000001"
def iso(t):return dt.datetime.fromtimestamp(t,F).isoformat()
def put(rows,e,state,t=T,context=None,**attrs):
    rows[e]={"entity_id":e,"state":str(state),"attributes":attrs,"last_reported":iso(t),
             "last_updated":iso(t),"context":{"id":context or "initial-"+e}}

def put_flow_proof(rows, acquired_at, sequence, *, session=FLOW_SESSION, value=2.4, reported_at=None):
    """Deliver one synthetic producer payload; leave the numeric HA sensor and heartbeat alone."""
    payload = {"value": value, "acquired_at": iso(acquired_at).replace("+00:00", "Z"),
               "session": session, "sequence": sequence}
    put(rows, h.FLOW_PROOF, json.dumps(payload), acquired_at if reported_at is None else reported_at)

def snapshot(t=T):
    out={}
    for e,s in [(h.HOUSE_MODE,"schedule"),(h.HOUSE_STATE,"at_home"),("select.zone_c_mode","AUTO"),(h.DAY,23.)]:put(out,e,s,t)
    put(out,h.PROOF,t,t,read_at=t,hot_water_pump="off",zone_c_pump="on",zone_c_departure_temp=52,ext_temp=4.5)
    for k,v in {"debit_estime":2.4,"code_defaut_wilo":0,"erreurs_consecutives":0,"puissance_electrique":37,
                "mode_regulation_brut":4,"consigne_bus_relative":64.5,"compteur_vie_module":22000}.items():put(out,h.WILO+k,v,t)
    put(out,"sensor.shellyplusuni_c88a7beb1558_temperature_2",52,t)
    put(out,"sensor.shellyplusuni_c88a7beb1558_temperature",46,t)
    for e,v in h.DANFOSS.items():
        put(out,e,"auto",t,temperature=21.5,at_home_setpoint=21.5,current_temperature=21.8,
          room_state="Normal",schedule={d:["06:00-22:00"] for d in h.DAYS},hvac_action="idle")
        put(out,v,"schedule",t)
    return out
def cold(rows,e,temp=20.3):
    rows[e]["attributes"].update(current_temperature=temp,hvac_action="heating")
def advance(rows,t,modbus=True):
    for e in rows:
        if e==h.DAY:continue
        rows[e]["last_reported"]=iso(t)
    if modbus:
        rr=rows[h.PROOF];rr["state"]=str(t);rr["attributes"]["read_at"]=t

def eve(rows,t=T,temp=20.0):
    for e in (h.EVE,h.LEAD,h.FOLLOWER):put(rows,e,"heat",t,temperature=21.5,current_temperature=temp,hvac_action="heating")
    put(rows,h.EVE_PLAN,"off",t,next_event=iso(t+7200));put(rows,h.EVE_AUTOMATION,"on",t)
    put(rows,h.EVE_ABSENT,"off",t);put(rows,h.EVE_COMFORT,21.5,t)

class Fake:
    def __init__(self):self.actions=[];self.bus=True;self.confirm=True
    def clear(self):return self.bus
    def read_confirmation(self,eid):return {}
    def write(self,eid,target,baseline):
        self.actions.append((eid,target,baseline))
        return {key:f"write-{len(self.actions)}-{key}" for key in h.refs_for(eid)} if self.confirm else None
    def apply(self,rows,now):
        eid,target,_=self.actions[-1]
        for key in h.refs_for(eid):
            row=rows[key];row["context"]={"id":f"write-{len(self.actions)}-{key}"}
            row["last_updated"]=iso(now)
            if eid==h.DAY:row["state"]=str(target)
            else:row["attributes"]["temperature"]=target
        if eid==h.LEAD:rows[h.EVE]["attributes"]["temperature"]=target

class DecisionTest(unittest.TestCase):
    def pick(self,r):return h.Decision().run(r,{},T)
    def test_selects_any_eligible_danfoss(self):
        for eid in h.danfoss_rooms():
            with self.subTest(eid=eid):
                r=snapshot();cold(r,eid)
                d=self.pick(r)
                self.assertEqual((d["duty"],d["order"]["eid"],d["order"]["want"]),("Danfoss",eid,22.))
    def test_valeric_opt_in_selects_danfoss_never_the_colder_eve(self):
        r=snapshot();eve(r);cold(r,h.VALERIC)
        r[h.EVE]["attributes"]["current_temperature"] = 18.
        d=h.Decision(valeric_danfoss=True).run(r,{},T)
        self.assertEqual((d["duty"],d["order"]["eid"],d["order"]["want"]),("Danfoss",h.VALERIC,22.))
        self.assertNotIn(h.EVE, d["zones"])

    def test_excludes_mitsubishi_old_valeric_and_manual(self):
        r=snapshot();e="climate.chambre_invite";cold(r,e)
        r[h.DANFOSS[e]]["state"]="manual"
        put(r,"climate.cuisine","heat",temperature=25,current_temperature=10)
        put(r,"climate.chambre_valeric","auto",temperature=25,current_temperature=10)
        d=self.pick(r);self.assertIsNone(d["order"]);self.assertEqual(d["excluded"][e],"manuel_preserve")
    def test_selects_eve_as_one_zone_not_two(self):
        r=snapshot();eve(r);d=self.pick(r)
        self.assertEqual((d["duty"],d["order"]["zone"]),("Ève",h.EVE))
        self.assertEqual(set(d["order"]["refs"]),{h.LEAD,h.FOLLOWER})
    def test_eve_override_preserved(self):
        r=snapshot();eve(r)
        for e in (h.EVE,h.LEAD,h.FOLLOWER):r[e]["attributes"]["temperature"]=22
        self.assertIsNone(self.pick(r)["order"])
    def test_avoid_imminent_program_transition(self):
        r=snapshot();eve(r);r[h.EVE_PLAN]["attributes"]["next_event"]=iso(T+240)
        self.assertIsNone(self.pick(r)["order"])
    def test_absence_ecs_and_stale_proof(self):
        for e,k,v in [(h.HOUSE_STATE,"state","away"),(h.PROOF,"hot_water_pump","on"),(h.PROOF,"read_at",T-100)]:
            r=snapshot();cold(r,"climate.cuisine_2")
            if k=="state":r[e][k]=v
            else:r[e]["attributes"][k]=v
            self.assertIsNone(self.pick(r)["order"])
    def test_marks_wilo_bottleneck_without_speculative_write(self):
        r=snapshot()
        for e in ("climate.cuisine_2","climate.salon_tv","climate.bureau"):cold(r,e)
        r[h.FLOW]["state"]="1.0"
        d=self.pick(r);self.assertEqual(d["duty"],"Wilo");self.assertIsNone(d["order"])
        self.assertEqual(d["room_decisions"]["climate.salon_tv"],d["reason"])

    def test_room_decisions_explain_cuisine_then_salon_tv(self):
        r=snapshot()
        cuisine, salon = "climate.cuisine_2", "climate.salon_tv"
        cold(r,cuisine,20.5)
        cold(r,salon,21.3)
        d=self.pick(r)
        self.assertEqual(d["room_decisions"][cuisine],"correction_locale_proposee")
        self.assertEqual(d["room_decisions"][salon],"ecart_sous_le_seuil")

        cold(r,salon,19.6)
        d=self.pick(r)
        self.assertEqual(d["order"]["eid"],salon)
        self.assertEqual(d["room_decisions"][cuisine],"autre_piece_prioritaire")
        r[cuisine]["attributes"]["temperature"]=22.
        d=h.Decision().run(r,{},T,quarantined={salon})
        self.assertEqual(d["room_decisions"][cuisine],"consigne_manuelle_ou_derogation")
        self.assertEqual(d["room_decisions"][salon],"actionneur_en_quarantaine")

    def test_room_diagnostics_report_local_filters_and_common_block(self):
        r=snapshot()
        cuisine, salon = "climate.cuisine_2", "climate.salon_tv"
        cold(r,cuisine,20.8)
        cold(r,salon,19.6)
        r[salon]["attributes"]["hvac_action"]="idle"
        d=self.pick(r)
        self.assertEqual(d["room_decisions"][cuisine],"tendance_non_etablie_et_ecart_insuffisant")
        self.assertEqual(d["room_decisions"][salon],"pas_de_demande_du_thermostat")
        r[h.PROOF]["attributes"]["hot_water_pump"]="on"
        d=self.pick(r)
        self.assertEqual(d["room_decisions"][salon],"priorite_ecs_ou_etat_inconnu")
        self.assertEqual(d["zones"][salon]["gap"],1.9)
    def test_warm_circuit_does_not_block_local_and_c_is_not_raised(self):
        r=snapshot();cold(r,"climate.cuisine_2")
        r[h.PROOF]["attributes"]["zone_c_departure_temp"]=59.2
        self.assertEqual(self.pick(r)["order"]["eid"],"climate.cuisine_2")
    def test_one_cold_room_does_not_raise_boiler(self):
        r=snapshot();cold(r,"climate.cuisine_2");r[h.PROOF]["attributes"]["zone_c_departure_temp"]=39
        self.assertIsNone(self.pick(r)["order"])
    def test_collective_shortfall_and_low_supply_raise_day_only(self):
        r=snapshot();eids=("climate.cuisine_2","climate.salon_tv","climate.bureau")
        for e in h.DANFOSS:r[e]["attributes"]["current_temperature"]=21.5
        for e in eids:cold(r,e)
        r[h.PROOF]["attributes"]["zone_c_departure_temp"]=39
        d=h.Decision();d.history.extend((T-i,{e:(20.4,21.5) for e in eids}) for i in (360,240,120))
        p=d.run(r,{},T)["order"];self.assertEqual((p["eid"],p["want"]),(h.DAY,23.5))
    def test_warm_stable_rooms_and_weather_allow_small_reduction(self):
        r=snapshot();d=h.Decision()
        d.history.extend((T-i,{e:(21.8,21.5) for e in h.DANFOSS}) for i in (360,240,120))
        with patch.object(h,"environment",return_value={"outside_30m":5,"ghi":30,"sun":15,"cloud":60}):
            p=d.run(r,{},T)["order"]
        self.assertEqual((p["eid"],p["want"]),(h.DAY,22.5))
    def test_near_zero_flow_blocks_boost_in_a_cold_room(self):
        r=snapshot()
        cold(r,"climate.salon_tv")
        r[h.FLOW]["state"]="0.08"
        self.assertEqual(self.pick(r)["reason"],"circulation_hydraulique_quasi_nulle")
        self.assertIsNone(self.pick(r)["order"])

    def test_stale_room_measurement_still_blocks_action(self):
        r=snapshot()
        eid="climate.salon_tv"
        cold(r,eid)
        r[eid]["last_reported"]=iso(T-h.ROOM_REPORT_AGE-60)
        self.assertIsNone(self.pick(r)["order"])

    def test_keeps_signed_delta(self):
        r=snapshot();r["sensor.shellyplusuni_c88a7beb1558_temperature"]["state"]="55"
        d=self.pick(r);self.assertEqual(d["hydraulic"]["delta"],-3.);self.assertLess(d["hydraulic"]["kw"],0.)
    def test_reads_recent_archives_without_modifying_them(self):
        d=h.Decision()
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"obs-2026-12-03-11.jsonl.gz"
            with gzip.open(p,"wt") as f:
                json.dump({"ts":T-60,"entities":{"climate.salon_tv":{"q":"ok","age":100,"a":{"current_temperature":20.3,"temperature":21.5}}}},f)
            before=p.read_bytes()
            d.seed(tmp,T)
            self.assertEqual(d.history[0][1]["climate.salon_tv"],(20.3,21.5))
            self.assertEqual(p.read_bytes(),before)


class ReportFreshnessTest(unittest.TestCase):
    def setUp(self):
        self.rows=snapshot()
        self.eid="climate.cuisine_2"
        self.row=self.rows[self.eid]
        cold(self.rows,self.eid,21.2)
        self.old=iso(T-3600)
        self.row.update(last_reported=self.old,last_updated=self.old)
        self.report={"entity_id":self.eid,"state":"auto","context":h.ctx(self.row),
                     "reported":iso(T-60),"updated":self.old}
        self.calls=[]

    def opener(self, req, timeout):
        self.calls.append((req,timeout))
        payload=json.dumps([self.report]).encode()

        class Response:
            def __enter__(self):return self
            def __exit__(self,*args):return None
            def geturl(self):return h.ROOT+"/template"
            def getcode(self):return 200
            def read(self,*args):return payload

        return Response()

    def refresh(self):
        h.refresh_room_reports(list(self.rows.values()),T,"synthetic-token",self.opener)

    def test_constant_room_enters_analysis_without_forcing_a_correction(self):
        before=h.Decision().run(self.rows,{},T)
        self.assertEqual(before["excluded"][self.eid],"rapport_thermostat_trop_ancien_ou_absent")
        self.refresh()
        self.assertEqual(len(self.calls),1)
        request,timeout=self.calls[0]
        self.assertEqual((request.full_url,timeout),(h.ROOT+"/template",3))
        self.assertIn(self.eid,json.loads(request.data)["template"])
        self.assertNotIn("climate.salon_tv",json.loads(request.data)["template"])
        after=h.Decision().run(self.rows,{},T)
        self.assertEqual(after["zones"][self.eid]["report_source"],"ha_live_state")
        self.assertEqual(after["zones"][self.eid]["gap"],.3)
        self.assertIsNone(after["order"])
        self.assertEqual(self.row["last_updated"],self.old)
        self.refresh()
        self.assertEqual(len(self.calls),1)

    def test_rejects_changed_or_unreliable_live_state(self):
        for fields in ({"context":"other"},{"updated":iso(T-120)},
                       {"state":"unavailable"},{"reported":iso(T-1800)},
                       {"reported":iso(T+60)},{"entity_id":[]}):
            with self.subTest(fields=fields), patch.dict(self.report,fields):
                self.refresh()
                self.assertEqual(self.row["last_reported"],self.old)
                self.assertNotIn(self.eid,h.zone_data(self.rows,T)[0])

    def test_failed_live_read_keeps_original_snapshot(self):
        with patch.object(self,"opener",side_effect=TimeoutError):
            self.refresh()
        self.assertEqual(self.row["last_reported"],self.old)
        self.assertIn("climate.salon_tv",h.zone_data(self.rows,T)[0])

    def test_quarantine_uses_live_report_at_stricter_age_only_for_affected_room(self):
        self.old=iso(T-600)
        self.row.update(state="heat",last_updated=self.old,last_reported=self.old)
        self.row["attributes"]["hvac_action"]="idle"
        self.report.update(state="heat",updated=self.old)
        put(self.rows,h.DANFOSS[self.eid],"manual",T-1000)
        self.rows["climate.salon_tv"].update(last_reported=self.old,last_updated=self.old)
        self.refresh()
        self.assertEqual(self.calls,[])
        h.refresh_room_reports(list(self.rows.values()),T,"synthetic-token",self.opener,quarantined={self.eid})
        self.assertEqual(len(self.calls),1)
        self.assertNotIn("climate.salon_tv",json.loads(self.calls[0][0].data)["template"])
        self.assertIsNotNone(h.isolated_manual_report(self.rows,self.eid,21.5,T-1200,T))

    def test_core_report_older_than_quarantine_limit_cannot_confirm_isolation(self):
        self.row.update(state="heat",last_updated=iso(T-1000),last_reported=iso(T-1000))
        self.row["attributes"]["hvac_action"]="idle"
        self.report.update(state="heat",updated=iso(T-1000),reported=iso(T-421))
        put(self.rows,h.DANFOSS[self.eid],"manual",T-1000)
        h.refresh_room_reports(list(self.rows.values()),T,"synthetic-token",self.opener,quarantined={self.eid})
        self.assertEqual(len(self.calls),1)
        self.assertIsNone(h.isolated_manual_report(self.rows,self.eid,21.5,T-1200,T))

class CoordinatorTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"journal.json";self.f=Fake()
        self.c=h.Coordinator(self.path,self.f,True);self.r=snapshot();cold(self.r,"climate.cuisine_2")
    def tick(self,t,update=True):
        advance(self.r,t,update)
        if h.FLOW_PROOF in self.r:
            put_flow_proof(self.r, t, 1 + int(t-T))
        return self.c.step(self.r,{},t)["session"]["phase"]
    def start(self):
        self.assertEqual(self.tick(T),"idle")
        self.assertEqual(self.tick(T+60),"pending")
        self.f.apply(self.r,T+60)
        self.assertEqual(self.tick(T+120),"active")
    def collective_deficit(self):
        self.r=snapshot()
        put_flow_proof(self.r, T, 1)
        for eid in h.DANFOSS:self.r[eid]["attributes"]["current_temperature"]=21.5
        rooms=("climate.cuisine_2","climate.salon_tv","climate.sejour",h.EVE)
        eve(self.r,temp=20.3)
        for eid in rooms:cold(self.r,eid)
        self.r[h.PROOF]["attributes"]["zone_c_departure_temp"]=39
        self.c.decision.history.extend(
            (T-offset,{eid:(20.4,21.5) for eid in rooms}) for offset in (360,240,120))
        return rooms

    def test_shared_circuit_guards_explain_all_four_affected_rooms_without_a_write(self):
        rooms=self.collective_deficit()
        for elapsed,blocker in ((0,"attente_nouvelle_lecture_diematic"),
                                (60,"attente_compteur_vie_wilo")):
            with self.subTest(blocker=blocker):
                self.assertEqual(self.tick(T+elapsed),"idle")
                decision=self.c.reply()["decision"]
                self.assertEqual(decision["proposed"]["zone"],h.DAY)
                self.assertEqual(decision["proposed"]["want"],23.5)
                self.assertEqual(decision["dispatch_blocker"],blocker)
                self.assertEqual({eid:decision["room_decisions"][eid] for eid in rooms},
                                 dict.fromkeys(rooms,blocker))
                self.assertEqual(decision["room_decisions"]["climate.bureau"],"ecart_sous_le_seuil")
                self.assertEqual(self.f.actions,[])

    def test_shared_circuit_reports_confirmation_then_return_and_keeps_manual_exclusion(self):
        rooms=self.collective_deficit()
        self.assertEqual(self.tick(T),"idle")
        self.r[h.WILO+"compteur_vie_module"]["state"]="22001"
        self.assertEqual(self.tick(T+60),"pending")
        self.assertEqual(self.f.actions,[(h.DAY,23.5,23.)])
        self.assertEqual(set(self.c.data["order"]["baseline"]),set(rooms))
        pending=self.c.reply()["decision"]["room_decisions"]
        self.assertEqual({eid:pending[eid] for eid in rooms},
                         dict.fromkeys(rooms,"confirmation_ha_en_attente"))

        self.f.apply(self.r,T+60)
        self.assertEqual(self.tick(T+120),"active")
        active=self.c.reply()["decision"]["room_decisions"]
        self.assertEqual({eid:active[eid] for eid in rooms},
                         dict.fromkeys(rooms,"derogation_en_cours"))
        self.assertEqual(active["climate.bureau"],"ecart_sous_le_seuil")

        manual="climate.sejour"
        self.r[h.DANFOSS[manual]]["state"]="manual"
        self.assertEqual(self.tick(T+180),"active")
        self.assertEqual(self.c.reply()["decision"]["room_decisions"][manual],"manuel_preserve")
        self.r[h.PROOF]["attributes"]["zone_c_departure_temp"]=58
        self.assertEqual(self.tick(T+240),"returning")
        returning=self.c.reply()["decision"]["room_decisions"]
        self.assertEqual(returning[manual],"manuel_preserve")
        self.assertTrue(all(returning[eid]=="restitution_en_cours" for eid in rooms if eid!=manual))
        self.assertEqual(self.f.actions,[(h.DAY,23.5,23.),(h.DAY,23.,23.)])

        stored=self.path.read_bytes()
        before_data,before_decision=copy.deepcopy(self.c.data),copy.deepcopy(self.c.last)
        self.c.reply()
        self.assertEqual((self.c.data,self.c.last),(before_data,before_decision))
        self.assertEqual(self.path.read_bytes(),stored)

        self.f.apply(self.r,T+240)
        self.assertEqual(self.tick(T+300),"idle")
        self.assertEqual(len(self.f.actions),2)

    def test_shared_circuit_keeps_local_cooldown_during_confirmation(self):
        rooms=self.collective_deficit()
        delayed="climate.salon_tv"
        self.c.data["cooldown"]={delayed:T-10}
        self.assertEqual(self.tick(T),"idle")
        self.assertEqual(self.c.reply()["decision"]["room_decisions"][delayed],"delai_entre_commandes")
        self.r[h.WILO+"compteur_vie_module"]["state"]="22001"
        self.assertEqual(self.tick(T+60),"pending")
        decisions=self.c.reply()["decision"]["room_decisions"]
        self.assertEqual(decisions[delayed],"delai_entre_commandes")
        self.assertTrue(all(decisions[eid]=="confirmation_ha_en_attente" for eid in rooms if eid!=delayed))
        self.assertEqual(self.f.actions,[(h.DAY,23.5,23.)])

    def test_shared_circuit_old_journal_without_room_baseline_keeps_global_status(self):
        rooms=self.collective_deficit()
        self.tick(T)
        self.r[h.WILO+"compteur_vie_module"]["state"]="22001"
        self.assertEqual(self.tick(T+60),"pending")
        self.f.apply(self.r,T+60)
        self.assertEqual(self.tick(T+120),"active")
        original=copy.deepcopy(self.c.data)
        for missing in (True,False):
            with self.subTest(baseline="absent" if missing else None):
                saved=copy.deepcopy(original)
                if missing:saved["order"].pop("baseline")
                else:saved["order"]["baseline"]=None
                self.assertTrue(h.validated_record(saved))
                self.path.write_text(json.dumps(saved))
                stored=self.path.read_bytes()
                self.c=h.Coordinator(self.path,self.f,True)
                self.assertEqual(self.tick(T+180),"active")
                reply=self.c.reply()
                self.assertIsNone(reply["error"])
                self.assertEqual(reply["session"]["order"]["zone"],h.DAY)
                self.assertTrue(all(reply["decision"]["room_decisions"][eid]!="derogation_en_cours"
                                    for eid in rooms))
                self.assertEqual(self.path.read_bytes(),stored)
                self.assertEqual(self.f.actions,[(h.DAY,23.5,23.)])
    def test_initial_retained_proof_not_enough(self):
        self.tick(T);self.tick(T+60,False);self.assertEqual(self.f.actions,[])
    def test_actual_cycle_two_writes_and_dwell(self):
        self.start();self.r["climate.cuisine_2"]["attributes"]["current_temperature"]=21.5
        self.assertEqual(self.tick(T+180),"returning")
        self.f.apply(self.r,T+180);self.assertEqual(self.tick(T+240),"idle")
        self.assertEqual(self.f.actions,[("climate.cuisine_2",22.,21.5),("climate.cuisine_2",21.5,21.5)])
        self.assertEqual(self.c.reply()["session"]["events"][-1]["end_temp"],21.5)
        cold(self.r,"climate.salon_tv")
        self.assertEqual(self.tick(T+300),"idle");self.assertEqual(len(self.f.actions),2)
    def test_poor_response_changes_next_decision_and_survives_restart(self):
        eid="climate.cuisine_2"
        self.c.decision.history.extend(
            (T-offset,{eid:(20.3,21.5)}) for offset in (480,360,240,120))
        self.start()
        for minute in range(3,20):
            self.assertEqual(self.tick(T+minute*60),"active")
        self.assertEqual(self.tick(T+20*60),"returning")
        self.f.apply(self.r,T+20*60)
        self.assertEqual(self.tick(T+21*60),"idle")
        key=h.trial_key(eid,22.)
        self.assertEqual(self.c.data["learning"][key]["result"],"defavorable")

        self.c=h.Coordinator(self.path,self.f,True)
        cold(self.r,"climate.salon_tv",20.4)
        self.tick(T+70*60)
        self.assertEqual(self.tick(T+71*60),"pending")
        self.assertEqual(self.f.actions,[(eid,22.,21.5),(eid,21.5,21.5),
                                         ("climate.salon_tv",22.,21.5)])

    def test_interrupted_trial_does_not_teach_a_bad_response(self):
        self.start()
        self.c=h.Coordinator(self.path,self.f,True)
        self.tick(T+20*60)
        self.f.apply(self.r,T+20*60)
        self.tick(T+21*60)
        self.assertEqual(self.c.data.get("learning"),{})

    def test_stable_policy_values_overcome_false_block_on_salon_tv(self):
        self.r=snapshot()
        eid="climate.salon_tv"
        cold(self.r,eid,20.6)
        for t in (T,T+60):
            advance(self.r,t)
            for e in (h.HOUSE_MODE,h.HOUSE_STATE,h.DANFOSS[eid]):
                self.r[e].pop("last_reported",None)
                self.r[e]["last_updated"]=iso(t-86400)
            self.c.step(self.r,{},t)
        self.assertEqual(self.f.actions,[(eid,22.,21.5)])

    def test_failed_local_trial_can_be_reconsidered_after_weather_changes(self):
        eid="climate.cuisine_2"
        self.c.data["learning"]={h.trial_key(eid,22.):{
            "result":"defavorable","at":T-3600,"outside":10.,"supply":52.,"goal":21.5}}
        self.start()
        self.assertEqual(self.f.actions,[(eid,22.,21.5)])

    def test_disablement_is_readonly(self):
        self.c.enabled=False;self.tick(T);self.tick(T+60);self.assertEqual(self.f.actions,[])
    def test_protects_manual_even_when_same_numeric_setting(self):
        self.start();self.r["climate.cuisine_2"]["context"]["id"]="new-person"
        self.assertEqual(self.tick(T+180),"attention");self.assertEqual(len(self.f.actions),1)
    def test_unattributed_send_not_replayed(self):
        self.f.confirm=False;self.tick(T);self.tick(T+60);self.f.apply(self.r,T+60)
        self.c=h.Coordinator(self.path,self.f,True)
        self.assertEqual(self.tick(T+300),"attention");self.assertEqual(len(self.f.actions),1)
        self.assertEqual(self.tick(T+360),"idle")
        eid="climate.cuisine_2"
        self.assertIsNone(self.c.data["danfoss_incidents"][eid]["command"]["confirmed_at"])
        self.r[eid]["attributes"]["temperature"]=21.5
        self.r[eid]["last_updated"]=iso(T+420)
        self.assertEqual(self.tick(T+420),"idle")
        self.assertIsNone(self.c.data["danfoss_incidents"][eid].get("resolved_at"))
        self.assertEqual(self.tick(T+1260),"idle")
        self.assertEqual(self.c.data["danfoss_incidents"][eid]["resolution"],"consigne_initiale_deja_retablie")
        self.assertEqual(len(self.f.actions),1)
    def test_restart_expiry_restores_only_if_still_owned(self):
        self.start();self.c=h.Coordinator(self.path,self.f,True)
        self.assertEqual(self.tick(T+1200),"returning");self.assertEqual(len(self.f.actions),2)
    def test_no_second_controller(self):
        self.f.bus=False;self.tick(T);self.tick(T+60);self.assertEqual(self.f.actions,[])
    def test_legacy_journal_and_manual_intent_are_read_at_dispatch(self):
        self.c.legacy_clear=lambda:False;self.tick(T);self.tick(T+60);self.assertEqual(self.f.actions,[])
        self.c.legacy_clear=lambda:True
        t=T+120;advance(self.r,t);changed=copy.deepcopy(self.r)
        changed[h.DANFOSS["climate.cuisine_2"]]["state"]="manual"
        self.c.step(self.r,{},t,lambda:changed);self.assertEqual(self.f.actions,[])
    def test_eve_half_write_not_counted(self):
        self.r=snapshot();eve(self.r);self.tick(T);self.tick(T+60)
        self.f.apply(self.r,T+60);self.r[h.FOLLOWER]["context"]["id"]="unconfirmed"
        self.assertEqual(self.tick(T+120),"pending");self.assertEqual(self.tick(T+300),"attention")

    def start_eve(self):
        self.r = snapshot()
        eve(self.r)
        self.start()
        self.assertEqual(self.f.actions, [(h.LEAD, 22., 21.5)])

    def test_valeric_cutover_preserves_open_eve_order_without_writing(self):
        self.start_eve()
        self.c = h.Coordinator(self.path, self.f, True, valeric_danfoss=True)
        status = self.c.step(self.r, {}, T+1200)
        self.assertIsNone(status["error"])
        self.assertEqual(status["decision"]["reason"], "ancien_ordre_eve_a_reconcilier")
        self.assertEqual(status["session"]["order"]["eid"], h.LEAD)
        self.assertEqual(self.f.actions, [(h.LEAD, 22., 21.5)])

    def test_eve_restores_both_heads_when_home_switches_to_night(self):
        self.start_eve()
        put(self.r, h.HOUSE_STATE, "asleep", T+180)
        automation = self.r[h.EVE_AUTOMATION]
        automation.update(last_changed=iso(T), last_updated=iso(T+180))
        automation["attributes"]["last_triggered"] = iso(T+180)
        self.assertEqual(self.tick(T+180), "returning")
        self.f.apply(self.r, T+180)
        self.assertEqual(self.tick(T+240), "idle")
        self.assertEqual(self.c.data["reason"], "retour_confirme_dans_ha")
        self.tick(T+900)
        self.assertEqual(self.f.actions, [(h.LEAD, 22., 21.5), (h.LEAD, 21.5, 21.5)])

    def test_eve_recognizes_manual_return_in_existing_attention_session(self):
        self.start_eve()
        # A journal left by 0.2.4.4 after the night guard refused the return.
        self.c.data["order"].pop("slot_end", None)
        self.c.mark(T+180, "programme_ou_propriete_modifie_aucun_ecrasement", phase="attention")
        self.c = h.Coordinator(self.path, self.f, True)
        put(self.r, h.HOUSE_STATE, "asleep", T+180)
        for eid in (h.LEAD, h.FOLLOWER):
            put(self.r, eid, "heat", T+240, context="manual-"+eid, temperature=21.5)
        self.assertEqual(self.tick(T+240), "idle")
        self.assertEqual(self.c.data["reason"], "consigne_initiale_deja_retablie")
        self.assertIsNone(self.c.data["last_evaluation"])
        self.assertEqual(self.f.actions, [(h.LEAD, 22., 21.5)])

    def test_eve_does_not_start_a_boost_after_switch_to_night_on_reread(self):
        self.r = snapshot()
        eve(self.r)
        self.tick(T)
        now = T+60
        advance(self.r, now)
        latest = copy.deepcopy(self.r)
        put(latest, h.HOUSE_STATE, "asleep", now)
        self.c.step(self.r, {}, now, lambda: latest)
        self.r = latest
        self.assertEqual(self.tick(T+120), "idle")
        self.assertEqual(self.f.actions, [])

    def test_eve_preserves_changed_manual_setpoint_and_diverging_heads(self):
        self.start_eve()
        put(self.r, h.HOUSE_STATE, "asleep", T+180)
        put(self.r, h.LEAD, "heat", T+180, context="manual", temperature=23.)
        self.assertEqual(self.tick(T+180), "attention")
        self.assertEqual(self.c.data["reason"], "consignes_des_tetes_eve_divergentes")
        self.assertEqual(self.f.actions, [(h.LEAD, 22., 21.5)])

    def test_eve_preserves_a_new_manual_target_on_both_heads(self):
        self.start_eve()
        put(self.r, h.HOUSE_STATE, "asleep", T+180)
        for eid in (h.LEAD, h.FOLLOWER):
            put(self.r, eid, "heat", T+180, context="manual-"+eid, temperature=23.)
        self.assertEqual(self.tick(T+180), "attention")
        self.assertEqual(self.c.data["reason"], "consigne_eve_modifiee")
        self.assertEqual(self.f.actions, [(h.LEAD, 22., 21.5)])

    def test_eve_checks_the_room_schedule_again_before_returning(self):
        self.start_eve()
        now = T+180
        advance(self.r, now)
        put(self.r, h.HOUSE_STATE, "asleep", now)
        latest = copy.deepcopy(self.r)
        put(latest, h.EVE_PLAN, "off", now, next_event=iso(T+3600))
        session = self.c.step(self.r, {}, now, lambda: latest)["session"]
        self.assertEqual(session["phase"], "attention")
        self.assertEqual(session["reason"], "creneau_local_eve_modifie")
        self.assertEqual(self.f.actions, [(h.LEAD, 22., 21.5)])

    def test_eve_checks_ownership_of_each_head_again_before_returning(self):
        self.start_eve()
        now = T+180
        advance(self.r, now)
        put(self.r, h.HOUSE_STATE, "asleep", now)
        latest = copy.deepcopy(self.r)
        put(latest, h.FOLLOWER, "heat", now, context="other-writer", temperature=22.)
        session = self.c.step(self.r, {}, now, lambda: latest)["session"]
        self.assertEqual(session["phase"], "attention")
        self.assertEqual(session["reason"], "propriete_de_la_derogation_eve_perdue")
        self.assertEqual(self.f.actions, [(h.LEAD, 22., 21.5)])

    def eve_recorder_refresh(self, now):
        history = {}
        for eid in (h.LEAD, h.FOLLOWER):
            attributed = copy.deepcopy(self.r[eid])
            # Core history omits context; the anchor was stored on confirmation.
            attributed.pop("context")
            row = self.r[eid]
            row["attributes"]["current_temperature"] = 20.5
            row["last_updated"] = iso(now)
            row["context"] = {"id":"ambient-"+eid, "user_id":None, "parent_id":None}
            historical = copy.deepcopy(row)
            historical.pop("context")
            history[eid] = [attributed, historical]
        self.f.eve_history = lambda start, end: history
        return history

    def test_eve_two_ambient_reports_then_confirmed_return_after_restart(self):
        self.start_eve()
        self.c = h.Coordinator(self.path, self.f, True)
        self.eve_recorder_refresh(T+840)
        self.assertEqual(self.tick(T+840), "active")
        self.r[h.EVE]["attributes"]["current_temperature"] = 21.5
        self.assertEqual(self.tick(T+900), "returning")
        self.f.apply(self.r, T+900)
        self.assertEqual(self.tick(T+960), "idle")
        self.assertEqual(self.c.data["reason"], "retour_confirme_dans_ha")
        self.assertEqual(self.f.actions, [(h.LEAD,22.,21.5),(h.LEAD,21.5,21.5)])

    def test_eve_manual_change_and_back_to_boost_not_erased_by_ambient_update(self):
        self.start_eve()
        history = self.eve_recorder_refresh(T+840)
        # Even if the latest live report looks like telemetry, the temporary
        # manual change and return to 22 in Recorder break continuity.
        middle = copy.deepcopy(history[h.LEAD][0])
        middle["last_updated"] = iso(T+600)
        middle["attributes"]["temperature"] = 23
        history[h.LEAD].insert(1,middle)
        self.assertEqual(self.tick(T+1260), "attention")
        self.assertEqual(self.f.actions, [(h.LEAD,22.,21.5)])

    def test_eve_refuses_explicit_manual_context_at_same_temperature(self):
        self.start_eve()
        self.eve_recorder_refresh(T+840)
        self.r[h.FOLLOWER]["context"]["user_id"] = "local-user"
        self.assertEqual(self.tick(T+1260), "attention")
        self.assertEqual(self.f.actions, [(h.LEAD,22.,21.5)])

    def test_eve_remembers_manual_context_seen_before_deadline_after_restart(self):
        self.start_eve()
        self.r[h.FOLLOWER]["context"] = {"id":"manual", "user_id":"user", "parent_id":None}
        self.r[h.FOLLOWER]["last_updated"] = iso(T+300)
        self.r[h.FOLLOWER]["attributes"]["current_temperature"] = 20.25
        self.assertEqual(self.tick(T+300), "attention")
        self.c = h.Coordinator(self.path, self.f, True)
        self.eve_recorder_refresh(T+840)
        self.r[h.EVE]["attributes"]["current_temperature"] = 21.5
        self.assertEqual(self.tick(T+900), "attention")
        self.assertEqual(self.f.actions, [(h.LEAD,22.,21.5)])

    def test_eve_latches_manual_on_reread_before_unreliable_recorder(self):
        self.start_eve()
        self.eve_recorder_refresh(T+840)
        now = T+900
        self.r[h.EVE]["attributes"]["current_temperature"] = 21.5
        advance(self.r,now)
        manual = copy.deepcopy(self.r)
        manual[h.FOLLOWER]["context"]["user_id"] = "local-user"
        with patch.object(self.f,"eve_history",return_value={}) as recorder:
            self.c.step(self.r,{},now,lambda:manual)
            recorder.assert_not_called()
        self.assertEqual(self.c.data["phase"],"attention")
        self.c = h.Coordinator(self.path,self.f,True)
        self.assertEqual(self.tick(T+1260),"attention")
        self.assertEqual(self.f.actions,[(h.LEAD,22.,21.5)])

    def test_eve_latches_manual_even_while_the_other_head_is_unavailable(self):
        self.start_eve()
        self.eve_recorder_refresh(T+840)
        valid = copy.deepcopy(self.r)
        self.r[h.FOLLOWER]["context"]["user_id"] = "local-user"
        self.r[h.LEAD]["state"] = "unavailable"
        self.assertEqual(self.tick(T+900),"attention")
        self.c = h.Coordinator(self.path,self.f,True)
        self.r = valid
        self.assertEqual(self.tick(T+1260),"attention")
        self.assertEqual(self.f.actions,[(h.LEAD,22.,21.5)])

    def test_eve_refuses_history_heat_mode_mismatch_even_with_matching_attributes(self):
        self.start_eve()
        history = self.eve_recorder_refresh(T+840)
        for row in history[h.LEAD]:
            row["state"] = "off"
        self.assertEqual(self.tick(T+1260), "attention")
        self.assertEqual(self.f.actions, [(h.LEAD,22.,21.5)])

    def test_eve_can_restore_just_after_deadline_with_real_backend_window(self):
        self.start_eve()
        history = self.eve_recorder_refresh(T+840)
        backend = h.Backend("synthetic-token")
        with patch.object(backend,"_recorder_history",return_value=history) as read:
            self.f.eve_history = backend.eve_history
            self.assertEqual(self.tick(T+1263), "returning")
            read.assert_called_once_with((h.LEAD,h.FOLLOWER),T+59,T+1263)
            backend.eve_history(T+59,T+1563)
            read.assert_called_once()
        self.assertEqual(self.f.actions, [(h.LEAD,22.,21.5),(h.LEAD,21.5,21.5)])

    def test_eve_refuses_recorder_missing_latest_update(self):
        self.start_eve()
        history = self.eve_recorder_refresh(T+840)
        history[h.FOLLOWER].pop()
        self.assertEqual(self.tick(T+1260), "attention")
        self.assertEqual(self.f.actions, [(h.LEAD,22.,21.5)])

    def test_eve_preserves_manual_change_while_reading_recorder(self):
        self.start_eve()
        now = T+900
        self.eve_recorder_refresh(T+840)
        self.r[h.EVE]["attributes"]["current_temperature"] = 21.5
        advance(self.r,now)
        changed = copy.deepcopy(self.r)
        changed[h.LEAD]["attributes"]["temperature"] = 23
        reads = iter((self.r,changed))
        session = self.c.step(self.r,{},now,lambda:next(reads))["session"]
        self.assertEqual(session["reason"],"consignes_des_tetes_eve_divergentes")
        self.assertEqual(self.f.actions, [(h.LEAD,22.,21.5)])

    def test_eve_does_not_confirm_or_repeat_a_return_with_one_unattributed_head(self):
        self.start_eve()
        put(self.r, h.HOUSE_STATE, "asleep", T+180)
        self.assertEqual(self.tick(T+180), "returning")
        self.f.apply(self.r, T+180)
        self.r[h.FOLLOWER]["context"]["id"] = "other-writer"
        self.assertEqual(self.tick(T+240), "returning")
        self.assertEqual(self.tick(T+360), "attention")
        self.assertEqual(self.c.data["confirmation_blocker"], "contexte_relecture_ha_non_concordant")
        self.assertNotIn("retour_confirme_dans_ha", [e["event"] for e in self.c.data["events"]])
        self.assertEqual(self.f.actions, [(h.LEAD, 22., 21.5), (h.LEAD, 21.5, 21.5)])
    def test_old_journals(self):
        base=self.path.parent
        self.assertTrue(h.legacy_journals_clear(base))
        p=base/"supervised_pilot.json";p.write_text('{"schema":1,"current":null,"history":[]}')
        self.assertTrue(h.legacy_journals_clear(base))
        p.write_text('{"schema":1,"current":{"phase":"manual_attention"},"history":[]}')
        self.assertFalse(h.legacy_journals_clear(base))
    def begin_reduction(self):
        self.r=snapshot()
        put_flow_proof(self.r, T, 1)
        self.c.decision.history.extend(
            (T-offset,{e:(21.8,21.5) for e in h.DANFOSS}) for offset in (480,360,240,120))
        weather=patch.object(h,"environment",return_value={
            "outside_30m":5., "ghi":300., "sun":25., "cloud":20.})
        weather.start()
        self.addCleanup(weather.stop)
        self.assertEqual(self.tick(T),"idle")
        self.assertEqual(self.tick(T+60),"idle")
        self.assertEqual(self.c.last["dispatch_blocker"],"attente_compteur_vie_wilo")
        self.r[h.WILO+"compteur_vie_module"]["state"]="22001"
        self.assertEqual(self.tick(T+120),"pending")
        self.assertEqual(self.f.actions,[(h.DAY,22.5,23.)])
        self.f.apply(self.r,T+120)
        self.assertEqual(self.tick(T+180),"active")

    def test_solar_reduction_delivers_cooler_water_and_preserves_comfort(self):
        self.begin_reduction()
        for minute in range(4,21):
            self.r[h.PROOF]["attributes"]["zone_c_departure_temp"]-=.12
            for eid in h.DANFOSS:
                self.r[eid]["attributes"]["current_temperature"]-=.012
            self.assertEqual(self.tick(T+minute*60),"active")
        self.assertEqual(self.tick(T+21*60),"returning")
        self.f.apply(self.r,T+21*60)
        self.assertEqual(self.tick(T+22*60),"idle")
        result=self.c.data["learning"][h.trial_key(h.DAY,22.5)]
        self.assertEqual(result["result"],"marge_preservee")
        self.assertLess(result["supply_change_c"],-1)
        self.assertLessEqual(result["worst_gap_c"],0)

    def test_reduction_restores_when_a_room_cools_but_waits_for_ecs(self):
        self.begin_reduction()
        cold(self.r,"climate.salon_tv",21.1)
        self.r[h.PROOF]["attributes"]["hot_water_pump"]="on"
        self.assertEqual(self.tick(T+240),"active")
        self.assertEqual(self.f.actions,[(h.DAY,22.5,23.)])
        self.r[h.PROOF]["attributes"]["hot_water_pump"]="off"
        self.assertEqual(self.tick(T+300),"returning")
        self.assertEqual(self.f.actions[-1],(h.DAY,23.,23.))

    def test_uncertain_circuit_c_keeps_the_global_lock(self):
        self.begin_reduction()
        self.r[h.DAY]["context"]["id"]="external"
        self.assertEqual(self.tick(T+240),"attention")
        cold(self.r,"climate.bureau")
        self.assertEqual(self.tick(T+300),"attention")
        self.assertEqual(self.c.unresolved_incidents(),{})
        self.assertEqual(self.f.actions,[(h.DAY,22.5,23.)])

    def test_allowlist_rejects_wilo_ecs_and_arbitrary_ac(self):
        b=h.Backend("",opener=lambda *args: self.fail("unexpected I/O"))
        for e in ("climate.cuisine",h.FLOW,"climate.hot_water_climate"):
            with self.assertRaises(ValueError):b.write(e,22,21.5)
        with self.assertRaises(ValueError):b.write(h.DAY,24,23)

class BackendTest(unittest.TestCase):
    def write(self,eid,target,baseline,rows):
        calls=[]
        class Response:
            def __init__(self,url):self.url=url
            def __enter__(self):return self
            def __exit__(self,*args):return None
            def geturl(self):return self.url
            def getcode(self):return 200
            def read(self,sz):return json.dumps(rows).encode()
        def open_req(req,timeout):
            calls.append((req.full_url,json.loads(req.data),req.get_method()))
            return Response(req.full_url)
        b=h.Backend("fake",open_req)
        return b.write(eid,target,baseline),calls
    def test_eve_sends_one_service_call_and_requires_both_results(self):
        r=snapshot();eve(r)
        for e in (h.LEAD,h.FOLLOWER):r[e]["attributes"]["temperature"]=22.
        receipt,calls=self.write(h.LEAD,22.,21.5,[r[h.LEAD],r[h.FOLLOWER]])
        self.assertEqual(set(receipt),{h.LEAD,h.FOLLOWER})
        self.assertEqual(calls,[(h.ROOT+"/services/climate/set_temperature",{"entity_id":[h.LEAD,h.FOLLOWER],"temperature":22.},"POST")])
        self.assertIsNone(self.write(h.LEAD,22.,21.5,[r[h.LEAD]])[0])
    def test_service_response_uses_the_final_change_for_each_entity(self):
        r=snapshot();eve(r)
        initial=copy.deepcopy(r[h.LEAD])
        for eid in (h.LEAD,h.FOLLOWER):
            r[eid]["attributes"]["temperature"]=22.
        changed=[r[h.LEAD],r[h.FOLLOWER]]
        self.assertIsNone(self.write(h.LEAD,22.,21.5,[*changed,initial])[0])
        self.assertEqual(self.write(h.LEAD,22.,21.5,[initial,*changed])[0],
                         {eid:h.ctx(r[eid]) for eid in (h.LEAD,h.FOLLOWER)})

    def test_diematic_sends_virtual_day_only(self):
        r=snapshot();r[h.DAY]["state"]="23.5"
        receipt,calls=self.write(h.DAY,23.5,23.,[r[h.DAY]])
        self.assertEqual(set(receipt),{h.DAY})
        self.assertEqual(calls,[(h.ROOT+"/services/number/set_value",{"entity_id":h.DAY,"value":23.5},"POST")])


class RESTCycleTest(unittest.TestCase):
    """Supervisor WebSocket results and independent REST views of Core's cache."""

    def setUp(self):
        import app

        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"journal.json"
        self.rows=snapshot()
        self.eid="climate.salon_tv"
        self.now=T
        self.actions=[]
        self.commands=[]
        self.receipt_empty=False
        self.websocket_timeout=False
        self.websocket_auth_ok=True
        self.websocket_result_id=1
        self.fast_read=None
        self.fast_reads=0
        self.history=[]
        cold(self.rows,self.eid,20.4)
        self.rows[self.eid]["attributes"].update(
            supported_features=1,hvac_modes=["auto","heat"],min_temp=6,max_temp=28,target_temp_step=.5)
        self.rows[h.DANFOSS[self.eid]]["attributes"]["options"]=["schedule","manual"]
        self.rows[h.HOUSE_MODE]["attributes"]["options"]=["schedule","pause"]
        self.rows[h.HOUSE_STATE]["attributes"]["options"]=["at_home","away"]
        self.recorder_selector_overrides={}
        self.pending=None
        self.backend=h.Backend("synthetic-rest-token",self.open)
        self.backend.guard.old_regulator_stopped=lambda:True
        self.controller=h.Coordinator(self.path,self.backend,True)
        self.app=app
        env=patch.dict("os.environ",{"SUPERVISOR_TOKEN":"synthetic-rest-token"})
        env.start()
        self.addCleanup(env.stop)
        opener=patch.object(app.urllib.request,"urlopen",self.open)
        opener.start()
        self.addCleanup(opener.stop)
        connector=patch.object(h,"connect",self.websocket)
        connector.start()
        self.addCleanup(connector.stop)

    @contextmanager
    def websocket(self, url, **options):
        self.assertEqual(url,"ws://supervisor/core/websocket")
        self.assertIsNone(options["proxy"])
        messages=[{"type":"auth_required"}]

        def send(raw):
            msg=json.loads(raw)
            if msg["type"]=="auth":
                self.assertEqual(msg,{"type":"auth","access_token":"synthetic-rest-token"})
                messages.append({"type":"auth_ok" if self.websocket_auth_ok else "auth_invalid"})
                return
            eid=msg["target"]["entity_id"]
            target=msg["service_data"]["temperature"]
            self.assertEqual(msg,{"id":1,"type":"call_service","domain":"climate","service":"set_temperature",
                                  "target":{"entity_id":eid},"service_data":{"temperature":target}})
            journal=json.loads(self.path.read_text())
            self.assertIn(journal["phase"],("pending","returning"))
            self.assertIsNone(journal["receipt"])
            self.assertIn(eid,h.DANFOSS)
            self.actions.append(target)
            self.commands.append((eid,target))
            state=copy.deepcopy(self.rows[eid])
            state["attributes"]["temperature"]=target
            state["context"]={"id":f"synthetic-ha-{len(self.actions)}","parent_id":None,"user_id":None}
            state["last_updated"]=iso(self.now)
            state["last_reported"]=iso(self.now)
            self.pending=state
            result={} if self.receipt_empty else {"context":state["context"]}
            if not self.websocket_timeout:
                messages.append({"id":self.websocket_result_id,"type":"result","success":True,"result":result})

        def recv(*, timeout):
            self.assertGreater(timeout,0)
            self.assertLessEqual(timeout,8)
            if not messages:
                self.assertTrue(self.websocket_timeout)
                raise TimeoutError
            return json.dumps(messages.pop(0))

        yield SimpleNamespace(send=send,recv=recv)

    def open(self, request, timeout):
        path=request.full_url
        if path.startswith(h.ROOT+"/history/period/"):
            query=parse_qs(urlsplit(path).query)
            self.assertEqual(request.get_method(),"GET")
            self.assertEqual(timeout,3)
            self.assertEqual(query["significant_changes_only"],["0"])
            ids=query["filter_entity_id"][0].split(",")
            self.assertEqual(ids,[self.eid,h.DANFOSS[self.eid],h.HOUSE_MODE,h.HOUSE_STATE])
            # Recorder's full REST response omits contexts. Selector states at
            # the query boundary can have a synthetic timestamp.
            def recorded(row, omitted):
                return {k:v for k,v in row.items() if k!="context"} | {
                    "attributes":{k:v for k,v in row["attributes"].items() if k not in omitted}
                }

            data=[[recorded(row,{"supported_features","hvac_modes","min_temp","max_temp","target_temp_step"})
                   for row in self.history]]
            for eid in ids[1:]:
                row=recorded(self.rows[eid],{"options"})
                row["last_updated"]=iso(T+59)
                row["attributes"].update(self.recorder_selector_overrides.get(eid,{}))
                if eid==h.HOUSE_STATE and getattr(self,"recorded_sleep",False):
                    anchor=iso(getattr(self,"recorded_house_anchor",T+59))
                    old={**row,"state":"at_home","last_updated":anchor,"last_changed":anchor}
                    row["last_updated"]=self.rows[eid]["last_updated"]
                    if getattr(self,"omit_sleep_changed",False):
                        row.pop("last_changed",None)
                    extra=getattr(self,"post_sleep_display_update",None)
                    if extra is not None:
                        row["last_updated"]=row["last_changed"]
                        earlier={k:v for k,v in row["attributes"].items()
                                 if k not in getattr(self,"added_house_attributes",())}
                        row["attributes"]={**earlier,"friendly_name":"Old name"}
                        old["attributes"]=row["attributes"]
                    data.append([old,*getattr(self,"extra_house_states",[]),row,*([extra] if extra else [])])
                else:
                    row.update(getattr(self,"recorded_policy_overrides",{}).get(eid,{}))
                    data.append([row])
        elif request.get_method()=="GET":
            self.assertEqual(path,h.ROOT+"/states")
            if timeout==3:
                self.fast_reads+=1
                data=list((self.fast_read() if self.fast_read else self.rows).values())
            else:
                data=list(self.rows.values())
        else:
            self.fail(f"unexpected HTTP write: {path}")

        class Response:
            def __enter__(self):return self
            def __exit__(self,*args):return None
            def geturl(self):return path
            def getcode(self):return 200
            def read(self,*args):return json.dumps(data).encode()

        return Response()

    def tick(self,elapsed):
        self.now=T+elapsed
        advance(self.rows,self.now)
        # Core can serve the same cached JSON even though these policy states are valid.
        for eid in (h.HOUSE_MODE,h.HOUSE_STATE,h.DANFOSS[self.eid]):
            if self.rows[eid]["state"]=="manual":
                continue
            policy_time = getattr(self,"sleep_time",None) if eid==h.HOUSE_STATE else None
            if policy_time is not None:
                self.rows[eid]["state"]="asleep"
            for key in ("last_reported","last_updated","last_changed"):
                self.rows[eid][key]=iso(policy_time if policy_time is not None else T-86400)
            if policy_time is not None:
                self.rows[eid]["last_changed"]=iso(getattr(self,"sleep_changed",policy_time))
                extra=getattr(self,"post_sleep_display_update",None)
                if extra:
                    self.rows[eid]["last_updated"]=extra["last_updated"]
                    self.rows[eid]["attributes"].update(extra["attributes"])
        raw=self.app.read_states()
        def reread():
            return {r["entity_id"]:r for r in self.app.read_states()}
        return self.controller.step({r["entity_id"]:r for r in raw},self.app.clean(raw,self.now),
                                    self.now,reread)["session"]

    def test_command_confirmation_response_and_return_using_core_payloads(self):
        self.assertEqual(self.tick(0)["phase"],"idle")
        self.assertEqual(self.tick(60)["phase"],"pending")
        self.assertEqual(self.tick(120)["phase"],"pending")
        # A report with the right context and temperature still needs an
        # attribute update dated after dispatch.
        self.rows[self.eid]={**self.pending,"last_updated":iso(T-60)}
        self.assertEqual(self.tick(140)["phase"],"pending")
        self.rows[self.eid]=self.pending
        self.assertEqual(self.tick(180)["phase"],"active")
        for elapsed in range(240,481,60):
            self.rows[self.eid]["attributes"]["current_temperature"]+=.15
            self.assertEqual(self.tick(elapsed)["phase"],"active")
        self.rows[self.eid]["attributes"]["current_temperature"]=21.5
        self.assertEqual(self.tick(600)["phase"],"returning")
        self.rows[self.eid]=self.pending
        done=self.tick(660)
        self.assertEqual(done["phase"],"idle")
        self.assertEqual(done["last_evaluation"]["result"],"amelioration_observee")
        self.assertEqual(self.actions,[22.,21.5])

    def test_power_loss_after_service_returns_only_owned_target_without_learning(self):
        self.tick(0)
        self.assertEqual(self.tick(60)["phase"],"pending")
        self.rows[self.eid]=self.pending
        self.controller=h.Coordinator(self.path,self.backend,True)
        self.assertEqual(self.tick(1200)["phase"],"active")
        self.assertIsNone(self.controller.trial)
        self.assertEqual(self.tick(1260)["phase"],"returning")
        self.rows[self.eid]=self.pending
        self.assertEqual(self.tick(1320)["phase"],"idle")
        self.assertEqual(self.actions,[22.,21.5])
        self.assertFalse(self.controller.data["learning"])

    def test_websocket_success_without_context_is_not_replayed_or_claimed(self):
        self.receipt_empty=True
        self.tick(0)
        self.assertEqual(self.tick(60)["phase"],"pending")
        self.assertEqual(self.controller.last["dispatch_blocker"],"service_ha_sans_contexte_attribuable")
        self.rows[self.eid]=self.pending
        self.assertEqual(self.tick(120)["phase"],"pending")
        self.assertIsNone(self.controller.data["receipt"])
        self.assertIsNone(self.controller.data.get("owned"))
        self.controller=h.Coordinator(self.path,self.backend,True)
        self.assertEqual(self.tick(240)["phase"],"attention")
        incident=self.tick(1200)["danfoss_incidents"][self.eid]
        self.assertEqual(incident["confirmation_blocker"],"service_ha_sans_contexte_attribuable")
        self.assertEqual(incident["dispatch"],"resultat_sans_contexte")
        self.assertEqual((incident["initial_setpoint"],incident["observed_setpoint"]),(21.5,22.))
        self.assertEqual(self.fast_reads,0)
        self.assertEqual(self.actions,[22.])

    def test_lost_websocket_result_after_command_is_not_replayed(self):
        self.websocket_timeout=True
        self.tick(0)
        self.assertEqual(self.tick(60)["phase"],"pending")
        self.rows[self.eid]=self.pending
        self.controller=h.Coordinator(self.path,self.backend,True)
        self.assertEqual(self.tick(240)["phase"],"attention")
        self.assertEqual(self.tick(1200)["danfoss_incidents"][self.eid]["dispatch"],
                         "envoi_possible_resultat_perdu")
        self.assertEqual(self.actions,[22.])
        self.assertEqual(self.fast_reads,0)

    def test_websocket_result_for_a_different_request_is_not_an_acknowledgement(self):
        self.websocket_result_id=2
        self.tick(0)
        self.assertEqual(self.tick(60)["phase"],"pending")
        self.assertIsNone(self.controller.data["receipt"])
        self.assertEqual(self.actions,[22.])
        self.assertEqual(self.fast_reads,0)

    def test_websocket_auth_failure_does_not_send_a_command(self):
        self.websocket_auth_ok=False
        self.tick(0)
        self.assertEqual(self.tick(60)["phase"],"pending")
        self.assertEqual(self.tick(240)["phase"],"attention")
        self.assertEqual(self.controller.data["danfoss_dispatch"],"echec_avant_envoi")
        self.assertEqual(self.actions,[])

    def test_unattributed_command_preserves_manual_choice_and_observes_manual_return(self):
        self.websocket_timeout=True
        self.tick(0)
        self.tick(60)
        self.rows[self.eid]=self.pending
        self.tick(240)
        self.tick(1260)
        for elapsed, target in ((1320,22.5),(1380,21.5)):
            when=T+elapsed
            put(self.rows,h.DANFOSS[self.eid],"manual",when)
            put(self.rows,self.eid,"heat",when,temperature=target,current_temperature=21.2)
            incident=self.tick(elapsed)["danfoss_incidents"][self.eid]
            self.assertEqual(self.actions,[22.])
            if target==22.5:
                self.assertNotIn("resolved_at",incident)
            else:
                self.assertEqual(incident["resolution"],"consigne_initiale_retablie_en_mode_manuel")

    def test_room_diagnostics_follow_the_common_dispatch_guard_and_active_session(self):
        cuisine="climate.cuisine_2"
        cold(self.rows,cuisine,20.5)
        self.tick(0)
        self.assertEqual(self.controller.reply()["decision"]["room_decisions"][cuisine],
                         "attente_nouvelle_lecture_diematic")
        self.fast_read=self.acknowledged_snapshot
        self.assertEqual(self.tick(60)["phase"],"active")
        rooms=self.controller.reply()["decision"]["room_decisions"]
        self.assertEqual(rooms[self.eid],"derogation_en_cours")
        self.assertEqual(rooms[cuisine],"autre_session_de_regulation_en_cours")

    def acknowledged_snapshot(self):
        stored=json.loads(self.path.read_text())
        eid=self.pending["entity_id"]
        self.assertIn(stored["phase"],("pending","returning"))
        self.assertEqual(stored["receipt"],{eid:h.ctx(self.pending)})
        return {**copy.deepcopy(self.rows),eid:copy.deepcopy(self.pending)}

    def test_confirms_before_ambient_update_and_restores_at_deadline(self):
        self.fast_read=self.acknowledged_snapshot
        self.tick(0)
        self.assertEqual(self.tick(60)["phase"],"active")
        self.assertEqual(self.fast_reads,1)
        self.history=[copy.deepcopy(self.rows[self.eid]),copy.deepcopy(self.pending)]
        self.rows[self.eid]=self.pending
        self.ambient_report(66)
        self.assertEqual(self.tick(120)["phase"],"active")
        done=self.tick(1200)
        self.assertEqual(done["reason"],"retour_confirme_dans_ha")
        self.assertEqual(done["phase"],"idle")
        self.assertEqual(self.fast_reads,2)
        self.assertEqual(self.actions,[22.,21.5])

    def finish_fast_fuel_trial(self):
        self.tick(0)
        self.assertEqual(self.tick(60)["phase"],"active")
        initial_fuel=self.controller.trial.fuel
        self.rows[self.eid]=self.pending
        for elapsed in range(120,1200,60):
            put(self.rows,h.FUEL_TOTAL,100+(elapsed-60)*.0001,T+elapsed)
            self.assertEqual(self.tick(elapsed)["phase"],"active")
        put(self.rows,h.FUEL_TOTAL,100.114,T+1200)
        done=self.tick(1200)
        self.assertEqual(done["reason"],"retour_confirme_dans_ha")
        self.assertEqual(done["phase"],"idle")
        self.assertEqual(self.fast_reads,2)
        self.assertEqual(self.actions,[22.,21.5])
        evaluation=done["last_evaluation"]["fuel_delta_l"]
        record=done["learning"][h.trial_key(self.eid,22.)]["fuel_delta_l"]
        self.assertEqual(evaluation,record)
        return initial_fuel,evaluation

    def test_fast_confirmation_preserves_fuel_delta_in_evaluation_and_learning(self):
        put(self.rows,h.FUEL_TOTAL,100,T)
        self.fast_read=self.acknowledged_snapshot
        initial_fuel,delta=self.finish_fast_fuel_trial()
        self.assertEqual(initial_fuel,100)
        self.assertAlmostEqual(delta,.114)

    def test_missing_fuel_reference_is_not_inferred_from_later_reads(self):
        self.fast_read=self.acknowledged_snapshot
        self.assertEqual(self.finish_fast_fuel_trial(),(None,None))

    def test_stale_fuel_reference_is_not_inferred_from_later_reads(self):
        put(self.rows,h.FUEL_TOTAL,100,T)

        def stale_fuel():
            rows=self.acknowledged_snapshot()
            rows[h.FUEL_TOTAL].update(last_reported=iso(T-601),last_updated=iso(T-601))
            return rows

        self.fast_read=stale_fuel
        self.assertEqual(self.finish_fast_fuel_trial(),(None,None))

    def test_invalid_fuel_reference_is_not_inferred_from_later_reads(self):
        put(self.rows,h.FUEL_TOTAL,"nan",T)
        self.fast_read=self.acknowledged_snapshot
        self.assertEqual(self.finish_fast_fuel_trial(),(None,None))

    def test_context_already_replaced_is_never_claimed_from_matching_target(self):
        def context_changed():
            rows=self.acknowledged_snapshot()
            rows[self.eid]["context"]["id"]="ordinary-ambient-report"
            self.rows=rows
            return rows

        self.fast_read=context_changed
        self.tick(0)
        self.assertEqual(self.tick(60)["phase"],"pending")
        self.assertEqual(self.controller.last["dispatch_blocker"],"contexte_relecture_ha_non_concordant")
        self.assertEqual(self.tick(240)["phase"],"attention")
        incident=self.tick(300)["danfoss_incidents"][self.eid]
        self.assertEqual(incident["confirmation_blocker"],"contexte_relecture_ha_non_concordant")
        self.assertEqual(self.fast_reads,1)
        self.assertEqual(self.actions,[22.])

    def test_concurrent_manual_setpoint_is_never_claimed_or_restored(self):
        def manually_changed():
            rows=self.acknowledged_snapshot()
            row=rows[self.eid]
            row["attributes"]["temperature"]=23.
            row["context"]={"id":"manual-change","parent_id":None,"user_id":"synthetic-user"}
            self.rows=rows
            return rows

        self.fast_read=manually_changed
        self.tick(0)
        self.assertEqual(self.tick(60)["phase"],"pending")
        self.assertEqual(self.controller.last["dispatch_blocker"],"consigne_relecture_ha_non_concordante")
        self.assertEqual(self.tick(240)["phase"],"attention")
        incident=self.tick(1200)["danfoss_incidents"][self.eid]
        self.assertEqual(incident["confirmation_blocker"],"consigne_relecture_ha_non_concordante")
        self.assertEqual(self.rows[self.eid]["attributes"]["temperature"],23.)
        self.assertEqual(self.fast_reads,1)
        self.assertEqual(self.actions,[22.])

    def test_fast_read_without_post_intent_update_waits_for_normal_poll(self):
        def cached():
            rows=self.acknowledged_snapshot()
            rows[self.eid]["last_updated"]=iso(T-1)
            return rows

        self.fast_read=cached
        self.tick(0)
        self.assertEqual(self.tick(60)["phase"],"pending")
        self.assertEqual(self.controller.last["dispatch_blocker"],"date_relecture_ha_hors_commande")
        self.rows[self.eid]=self.pending
        self.assertEqual(self.tick(120)["phase"],"active")
        self.assertEqual(self.actions,[22.])

    def test_external_mode_change_blocks_matching_receipt(self):
        def manually_changed():
            rows=self.acknowledged_snapshot()
            put(rows,h.DANFOSS[self.eid],"manual",self.now)
            self.rows=rows
            return rows

        self.fast_read=manually_changed
        self.tick(0)
        self.assertEqual(self.tick(60)["phase"],"pending")
        self.assertEqual(self.controller.last["dispatch_blocker"],"politique_relecture_danfoss_non_concordante")
        self.assertEqual(self.tick(240)["phase"],"attention")
        self.assertEqual(self.actions,[22.])

    def test_interruption_during_fast_read_preserves_receipt_and_never_resends(self):
        def interrupted():
            self.acknowledged_snapshot()
            raise KeyboardInterrupt

        self.fast_read=interrupted
        self.tick(0)
        with self.assertRaises(KeyboardInterrupt):
            self.tick(60)
        saved=json.loads(self.path.read_text())
        self.assertEqual(saved["phase"],"pending")
        self.assertEqual(saved["receipt"],{self.eid:h.ctx(self.pending)})
        self.rows[self.eid]=self.pending
        self.controller=h.Coordinator(self.path,self.backend,True)
        self.assertEqual(self.tick(120)["phase"],"active")
        self.assertIsNone(self.controller.trial)
        self.assertEqual(self.fast_reads,1)
        self.assertEqual(self.actions,[22.])

    def begin_danfoss(self):
        self.tick(0)
        self.assertEqual(self.tick(60)["phase"],"pending")
        self.history=[copy.deepcopy(self.rows[self.eid]),copy.deepcopy(self.pending)]
        self.rows[self.eid]=self.pending
        self.assertEqual(self.tick(120)["phase"],"active")

    def ambient_report(self, elapsed, **context):
        row=copy.deepcopy(self.rows[self.eid])
        row.update(last_updated=iso(T+elapsed),last_reported=iso(T+elapsed),
                   context={"id":f"report-{elapsed}","parent_id":None,"user_id":None,**context})
        row["attributes"]["current_temperature"]+=.1
        self.rows[self.eid]=row
        self.history.append(copy.deepcopy(row))

    def begin_secondary_boost(self):
        class Adaptive(h.Coordinator):
            policy_v21 = True
            concurrent_heating = True

        self.controller = Adaptive(self.path,self.backend,True)
        self.rows[self.eid]["attributes"].update(current_temperature=21.5, hvac_action="idle")
        self.eid = "climate.chambre_monique"
        self.rows[h.HOUSE_STATE]["state"] = "asleep"
        self.rows[self.eid]["attributes"].update(
            temperature=19., at_home_setpoint=19., away_setpoint=19.,
            current_temperature=18.7, hvac_action="heating", regulation_state="Heating")
        self.begin_danfoss()
        self.ambient_report(375)
        self.assertEqual(self.tick(390)["phase"],"active")

    def report_deadband(self, **context):
        self.ambient_report(680, **context)
        for row in (self.rows[self.eid],self.history[-1]):
            row["attributes"].update(current_temperature=19.5, hvac_action="idle",
                                     regulation_state="Deadband")

    def test_danfoss_reaches_deadband_and_restores_once(self):
        self.begin_secondary_boost()
        self.report_deadband()
        self.assertEqual(self.tick(690)["phase"],"returning")
        self.rows[self.eid] = self.pending
        done = self.tick(720)
        self.assertEqual(done["reason"],"retour_confirme_dans_ha")
        self.assertEqual(done["phase"],"idle")
        self.assertNotIn(self.eid,done["danfoss_incidents"])
        self.tick(750)
        self.assertEqual(self.commands,[(self.eid,19.5),(self.eid,19.)])

    def test_danfoss_deadband_with_user_context_preserves_override(self):
        self.begin_secondary_boost()
        self.report_deadband(user_id="human")
        self.assertEqual(self.tick(690)["reason"],h.DANFOSS_EXTERNAL)
        self.ambient_report(710)
        self.assertIn(self.eid,self.tick(720)["danfoss_incidents"])
        self.assertEqual(self.commands,[(self.eid,19.5)])

    def test_only_coherent_danfoss_telemetry_transitions_are_accepted(self):
        heating = dict(state="auto", attributes=dict(
            temperature=19.5, hvac_action="heating", regulation_state="Heating"))
        idle = dict(state="auto", attributes=dict(
            temperature=19.5, hvac_action="idle", regulation_state="Deadband"))
        self.assertTrue(h.telemetry_only(idle, heating))
        self.assertTrue(h.telemetry_only(heating, idle))
        for change in (dict(temperature=20), dict(manual_setpoint=18), dict(schedule={}),
                       dict(hvac_action="heating"), dict(regulation_state="Unknown"),
                       dict(regulation_state=None), dict(room_state="Away")):
            with self.subTest(change=change):
                other = dict(idle, attributes={**idle["attributes"], **change})
                self.assertFalse(h.telemetry_only(heating, other))
        self.assertFalse(h.telemetry_only(dict(heating,state="heat"),dict(idle,state="heat")))

    def test_ambient_context_change_and_restart_restore_once_with_relecture(self):
        self.begin_danfoss()
        self.ambient_report(600)
        self.assertEqual(self.tick(601)["phase"],"active")
        self.controller=h.Coordinator(self.path,self.backend,True)
        self.assertEqual(self.tick(1200)["phase"],"returning")
        self.assertEqual(self.actions,[22.,21.5])
        self.assertEqual(self.tick(1230)["phase"],"returning")
        self.rows[self.eid]=self.pending
        done=self.tick(1260)
        self.assertEqual(done["phase"],"idle")
        self.assertEqual(done["last_evaluation"]["result"],"effet_non_mesurable")
        self.assertEqual(self.actions,[22.,21.5])

    def sleep_after_confirmation(self):
        self.begin_danfoss()
        self.sleep_time=T+373
        self.recorded_sleep=True
        self.ambient_report(640)
        self.ambient_report(945)
        self.ambient_report(1190)

    def test_sleep_transition_returns_only_existing_confirmed_boost_even_after_restart(self):
        self.rows[self.eid]["attributes"]["schedule"]={d:["00:00-08:00","10:00-24:00"] for d in h.DAYS}
        self.sleep_after_confirmation()
        self.controller=h.Coordinator(self.path,self.backend,True)
        self.assertEqual(self.tick(1200)["phase"],"returning")
        self.rows[self.eid]=self.pending
        done=self.tick(1260)
        self.assertEqual(done["reason"],"retour_confirme_dans_ha")
        self.assertEqual(self.tick(1320)["phase"],"idle")
        self.assertEqual(self.commands,[(self.eid,22.),(self.eid,21.5)])

    def test_sleep_transition_with_unchanged_owned_context_still_proves_house_policy(self):
        self.begin_danfoss()
        self.sleep_time=T+373
        self.recorded_sleep=True
        self.rows[self.eid]["last_reported"]=iso(T+1190)
        self.assertEqual(self.tick(1200)["phase"],"returning")
        self.rows[self.eid]=self.pending
        self.assertEqual(self.tick(1260)["reason"],"retour_confirme_dans_ha")
        self.assertEqual(self.actions,[22.,21.5])

    def test_sleep_transition_without_recorder_proof_never_writes_return(self):
        self.sleep_after_confirmation()
        self.recorded_sleep=False
        self.tick(1200)
        incident=self.tick(1260)["danfoss_incidents"][self.eid]
        self.assertEqual(incident["recorder_reason"],"transition_nuit_danfoss_non_prouvee")
        self.assertEqual(self.actions,[22.])

    def test_sleep_attribute_refresh_is_not_the_switch_to_sleep(self):
        self.sleep_after_confirmation()
        self.sleep_changed=T+60  # Same instant as the boost dispatch; before confirmation.
        self.tick(1200)
        incident=self.tick(1260)["danfoss_incidents"][self.eid]
        self.assertEqual(incident["recorder_reason"],"transition_nuit_danfoss_non_prouvee")
        self.assertEqual(self.actions,[22.])

    def test_sleep_row_requires_an_explicit_recorder_transition_timestamp(self):
        self.sleep_after_confirmation()
        self.omit_sleep_changed=True
        self.tick(1200)
        incident=self.tick(1260)["danfoss_incidents"][self.eid]
        self.assertEqual(incident["recorder_reason"],"transition_nuit_danfoss_non_prouvee")
        self.assertEqual(self.actions,[22.])

    def test_sleep_return_requires_anchored_room_and_house_policy_records(self):
        self.sleep_after_confirmation()
        for selector in (h.DANFOSS[self.eid], h.HOUSE_MODE):
            for attrs in ({"last_updated":None}, {"last_changed":None},
                          {"last_updated":iso(T+1500)}, {"last_changed":iso(T+1500)}):
                with self.subTest(selector=selector,broken=attrs):
                    self.recorded_policy_overrides={selector:attrs}
                    self.now=T+1200
                    rows=copy.deepcopy(self.rows)
                    put(rows,h.HOUSE_STATE,"asleep",self.sleep_time)
                    self.assertEqual(h.danfoss_history_blocker(
                        self.backend.danfoss_history(self.eid,T+59,self.now),rows,
                        self.controller.data["order"],T+60,T+120,
                        self.controller.data["confirmed_update"],self.now,sleep_transition=True),
                        "continuite_selecteur_non_prouvee")
        self.recorded_policy_overrides={h.HOUSE_MODE:{"last_updated":None}}
        self.tick(1200)
        self.assertIn(self.eid,self.tick(1260)["danfoss_incidents"])
        self.assertEqual(self.actions,[22.])

    def test_sleep_return_requires_anchor_inside_requested_history(self):
        self.sleep_after_confirmation()
        self.recorded_house_anchor=T-1
        self.tick(1200)
        incident=self.tick(1260)["danfoss_incidents"][self.eid]
        self.assertEqual(incident["recorder_reason"],"transition_nuit_danfoss_non_prouvee")
        self.assertEqual(self.actions,[22.])

    def test_one_sleep_transition_with_a_later_rename_can_return(self):
        self.sleep_after_confirmation()
        self.post_sleep_display_update={"entity_id":h.HOUSE_STATE,"state":"asleep",
            "attributes":{"friendly_name":"New name"},"last_updated":iso(T+500),
            "last_changed":iso(self.sleep_time)}
        self.assertEqual(self.tick(1200)["phase"],"returning")
        self.rows[self.eid]=self.pending
        self.assertEqual(self.tick(1260)["reason"],"retour_confirme_dans_ha")
        self.assertEqual(self.actions,[22.,21.5])

    def test_post_sleep_meaningful_attribute_update_does_not_authorize_return(self):
        self.sleep_after_confirmation()
        self.added_house_attributes=("policy_source",)
        self.post_sleep_display_update={"entity_id":h.HOUSE_STATE,"state":"asleep",
            "attributes":{"friendly_name":"New name","policy_source":"different"},
            "last_updated":iso(T+500),"last_changed":iso(self.sleep_time)}
        self.tick(1200)
        incident=self.tick(1260)["danfoss_incidents"][self.eid]
        self.assertEqual(incident["recorder_reason"],"transition_nuit_danfoss_non_prouvee")
        self.assertEqual(self.actions,[22.])

    def test_sleep_quarantine_closes_after_manual_return_in_auto_without_write(self):
        self.sleep_after_confirmation()
        self.recorded_sleep=False
        self.tick(1200)
        self.assertIn(self.eid,self.tick(1260)["danfoss_incidents"])
        self.ambient_report(1300,user_id="human")
        self.rows[self.eid]["attributes"]["temperature"]=21.5
        self.controller=h.Coordinator(self.path,self.backend,True)
        done=self.tick(1320)
        self.assertEqual(done["danfoss_incidents"][self.eid]["resolution"],
                         "consigne_initiale_deja_retablie")
        self.assertEqual(self.actions,[22.])

    def test_sleep_transition_does_not_hide_an_intervening_policy_change(self):
        self.sleep_after_confirmation()
        self.extra_house_states=[{"entity_id":h.HOUSE_STATE,"state":"away",
                                  "attributes":{},"last_updated":iso(T+250)}]
        self.tick(1200)
        self.assertIn(self.eid,self.tick(1260)["danfoss_incidents"])
        self.assertEqual(self.actions,[22.])

    def test_sleep_transition_does_not_hide_manual_thermostat_change(self):
        self.sleep_after_confirmation()
        self.history[-2]["attributes"]["temperature"]=22.5
        self.tick(1200)
        incident=self.tick(1260)["danfoss_incidents"][self.eid]
        self.assertEqual(incident["recorder_reason"],"changement_thermostat_non_thermique")
        self.assertEqual(self.actions,[22.])

    def test_sleep_transition_does_not_rewrite_old_target_in_new_room_slot(self):
        self.rows[self.eid]["attributes"].update(
            schedule={d:["06:00-12:15"] for d in h.DAYS},away_setpoint=17.)
        self.begin_danfoss()
        self.sleep_time=T+373
        self.recorded_sleep=True
        self.assertIn(self.eid,self.tick(900)["danfoss_incidents"])
        self.ambient_report(960)
        self.rows[self.eid]["attributes"]["temperature"]=17.
        self.assertEqual(self.tick(960)["danfoss_incidents"][self.eid]["resolution"],
                         "consigne_nouveau_creneau_confirmee")
        self.assertEqual(self.actions,[22.])

    def test_legacy_attention_recovers_with_recorded_transition_and_preserves_events(self):
        self.begin_danfoss()
        self.ambient_report(600)
        self.controller.data["order"].pop("slot_end")
        self.controller.data.pop("confirmed_update")
        reason="changement_externe_ou_observation_invalide_aucun_ecrasement"
        self.controller.mark(T+601,reason,phase="attention",learning={"prior":{"at":T-10}})
        self.controller=h.Coordinator(self.path,self.backend,True)
        self.assertEqual(self.tick(1200)["phase"],"returning")
        self.rows[self.eid]=self.pending
        done=self.tick(1260)
        self.assertEqual(done["phase"],"idle")
        self.assertEqual(done["learning"],{"prior":{"at":T-10}})
        self.assertIn(reason,[event["event"] for event in done["events"]])
        self.assertIn("reprise_restitution_danfoss_verifiee",[event["event"] for event in done["events"]])
        self.assertEqual(self.actions,[22.,21.5])

    def test_manual_same_setting_cancels_return_even_after_later_ambient_report(self):
        self.begin_danfoss()
        self.ambient_report(600,user_id="human")
        self.assertEqual(self.tick(601)["phase"],"attention")
        self.ambient_report(1100)
        status=self.tick(1200)
        self.assertEqual(status["phase"],"idle")
        self.assertEqual(status["danfoss_incidents"][self.eid]["reason"],h.DANFOSS_EXTERNAL)
        self.assertEqual(self.actions,[22.])
        self.ambient_report(1260,user_id="human")
        self.rows[self.eid]["attributes"]["temperature"]=21.5
        incident=self.tick(1260)["danfoss_incidents"][self.eid]
        self.assertEqual(incident["resolution"],"consigne_initiale_deja_retablie")
        self.assertEqual(self.actions,[22.])

    def test_history_with_intervening_setpoint_or_missing_anchor_never_restores(self):
        self.begin_danfoss()
        self.ambient_report(600)
        self.history[-1]["attributes"]["temperature"]=22.5
        self.ambient_report(1100)
        self.assertEqual(self.tick(1200)["phase"],"attention")
        self.assertEqual(self.controller.last["danfoss_history_blocker"],"changement_thermostat_non_thermique")
        self.history=self.history[-1:]
        status=self.tick(1260)
        self.assertEqual(status["phase"],"idle")
        self.assertEqual(status["danfoss_incidents"][self.eid]["recorder_reason"],"commande_confirmee_absente_du_recorder")
        self.assertEqual(self.controller.last["danfoss_history_blocker"],"commande_confirmee_absente_du_recorder")
        self.assertEqual(self.actions,[22.])

    def test_recorded_selector_attributes_must_match_when_present(self):
        self.begin_danfoss()
        self.ambient_report(600)
        self.recorder_selector_overrides[h.HOUSE_MODE]={"options":["schedule","at_home"]}
        self.assertEqual(self.tick(1200)["phase"],"attention")
        self.assertEqual(self.controller.last["danfoss_history_blocker"],"attributs_selecteur_non_concordants")
        self.assertEqual(self.actions,[22.])

    def test_missing_thermostat_policy_attribute_is_not_treated_as_a_capability(self):
        self.begin_danfoss()
        self.ambient_report(600)
        self.history[-1]["attributes"].pop("at_home_setpoint")
        self.assertEqual(self.tick(1200)["phase"],"attention")
        self.assertEqual(self.controller.last["danfoss_history_blocker"],"attributs_thermostat_non_concordants")
        self.assertEqual(self.actions,[22.])

    def test_manual_restore_closes_legacy_attention_without_recorder_or_command(self):
        self.begin_danfoss()
        self.controller.data["order"].pop("slot_end")
        self.controller.data.pop("confirmed_update")
        self.controller.mark(T+601,"changement_externe_ou_observation_invalide_aucun_ecrasement",phase="attention")
        self.controller=h.Coordinator(self.path,self.backend,True)
        self.ambient_report(1100,user_id="human")
        self.rows[self.eid]["attributes"]["temperature"]=21.5
        with patch.object(self.backend,"danfoss_history",side_effect=AssertionError("unexpected history read")):
            done=self.tick(1200)
        self.assertEqual(done["phase"],"idle")
        self.assertEqual(done["reason"],"consigne_initiale_deja_retablie")
        self.assertEqual(self.actions,[22.])

    def test_reread_detects_manual_change_after_history_lookup(self):
        self.begin_danfoss()
        self.ambient_report(600)
        history=self.backend.danfoss_history

        def intervene(*args):
            events=history(*args)
            self.ambient_report(1200,user_id="human")
            return events

        with patch.object(self.backend,"danfoss_history",side_effect=intervene):
            self.tick(1200)
        self.assertIn(self.eid,self.tick(1260)["danfoss_incidents"])
        self.assertEqual(self.actions,[22.])

    def test_slot_change_waits_for_current_program_instead_of_rewriting_baseline(self):
        self.rows[self.eid]["attributes"].update(
            schedule={d:["06:00-12:15"] for d in h.DAYS},away_setpoint=17.)
        self.begin_danfoss()
        self.assertIn(self.eid,self.tick(900)["danfoss_incidents"])
        self.assertEqual(self.actions,[22.])
        self.ambient_report(960)
        self.rows[self.eid]["attributes"]["temperature"]=17.
        self.assertEqual(self.tick(960)["danfoss_incidents"][self.eid]["resolution"],
                         "consigne_nouveau_creneau_confirmee")
        self.assertEqual(self.actions,[22.])

    def test_quarantine_persists_and_another_room_runs_only_with_bounded_interactions(self):
        self.begin_danfoss()
        self.ambient_report(600)
        self.history=[]
        self.assertEqual(self.tick(1200)["phase"],"attention")
        quarantined=self.tick(1260)["danfoss_incidents"][self.eid]
        self.assertEqual(quarantined["reason"],"historique_danfoss_non_probant")
        self.assertNotIn("command",quarantined)
        disk=json.loads(self.path.read_text())
        self.assertEqual(disk["danfoss_incidents"][self.eid]["command"]["order"]["eid"],self.eid)
        self.controller=h.Coordinator(self.path,self.backend,True)
        other="climate.bureau"
        cold(self.rows,other,20.3)
        self.tick(1320)
        self.rows[h.WILO+"compteur_vie_module"]["state"]="22001"
        self.tick(1380)
        self.assertEqual(self.commands,[(self.eid,22.)])
        put(self.rows,self.eid,"heat",T+1440,temperature=21.,current_temperature=21.5,
            hvac_action="idle",room_state="Normal")
        put(self.rows,h.DANFOSS[self.eid],"manual",T+1440)
        self.tick(1440)
        self.tick(1680)
        self.assertEqual(self.commands,[(self.eid,22.)])
        self.tick(1740)
        self.assertEqual(self.controller.last["dispatch_blocker"],"independance_essai_local_non_confirmee")
        self.rows[h.WILO+"compteur_vie_module"]["state"]="22002"
        self.assertEqual(self.tick(1800)["phase"],"pending")
        self.assertEqual(self.commands,[(self.eid,22.),(other,22.)])
        self.rows[other]=self.pending
        self.assertEqual(self.tick(1860)["phase"],"active")
        # A new demand in the affected room invalidates the independent trial.
        self.rows[self.eid]["attributes"]["hvac_action"]="heating"
        self.assertEqual(self.tick(1920)["phase"],"returning")
        self.assertEqual(self.commands[-1],(other,21.5))
        self.rows[other]=self.pending
        done=self.tick(1980)
        self.assertIn(self.eid,done["danfoss_incidents"])
        self.assertIsNone(done["danfoss_incidents"][self.eid].get("resolved_at"))
        self.assertFalse(done["learning"])

    def test_quarantine_excludes_circuit_c_even_when_collective_deficit_justifies_it(self):
        self.begin_danfoss()
        self.ambient_report(600)
        self.history=[]
        self.tick(1200)
        self.tick(1260)
        self.rows[h.PROOF]["attributes"]["zone_c_departure_temp"]=39
        for eid in ("climate.bureau","climate.cuisine_2","climate.sejour"):
            cold(self.rows,eid)
        self.rows[h.WILO+"compteur_vie_module"]["state"]="22001"
        for elapsed in range(1320,1800,60):
            self.tick(elapsed)
        self.assertEqual(self.controller.last["deferred"][h.DAY],"interaction_avec_incident_danfoss")
        self.assertEqual(self.commands,[(self.eid,22.)])

    def test_deadline_does_not_wait_for_two_reports_and_follow_up_is_read_only(self):
        self.begin_danfoss()
        raw=self.app.read_states

        def rereport_without_new_measurement():
            rows=raw()
            next(r for r in rows if r["entity_id"]==self.eid)["last_reported"]=iso(T+60)
            return rows

        with patch.object(self.app,"read_states",side_effect=rereport_without_new_measurement):
            for elapsed in range(180,1200,60):
                self.assertEqual(self.tick(elapsed)["phase"],"active")
            self.assertEqual(self.tick(1200)["phase"],"returning")
        self.rows[self.eid]=self.pending
        done=self.tick(1260)
        self.assertEqual(done["last_evaluation"]["result"],"effet_non_mesurable")
        self.assertFalse(done["learning"])
        self.rows[self.eid]["attributes"]["current_temperature"]=21.5
        self.assertEqual(self.tick(1320)["last_evaluation"]["result"],"effet_non_mesurable")
        done=self.tick(1380)
        self.assertTrue(done["last_evaluation"]["apres_restitution"])
        self.assertFalse(done["learning"])
        self.assertEqual(self.actions,[22.,21.5])

class DashboardTest(unittest.TestCase):
    def test_decision_served_from_normal_ingress_routes(self):
        import app
        import threading
        from urllib.request import urlopen
        r=snapshot();cold(r,"climate.entree")
        with tempfile.TemporaryDirectory() as tmp:
            d=h.Coordinator(Path(tmp)/"j.json",Fake(),False)
            view=d.step(r,app.clean(list(r.values()),T),T)
        with app.LOCK:old=app.STATUS.copy()
        app.update_status(house_control=view)
        server=app.ThreadingHTTPServer(("127.0.0.1",0),app.Handler)
        t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
        root=f"http://127.0.0.1:{server.server_port}"
        try:
            with urlopen(root+"/api/status/house_control",timeout=3) as res:live=json.load(res)
            self.assertEqual(live["decision"]["proposed"]["zone"],"climate.entree")
            self.assertNotIn("refs",live["decision"]["proposed"])
            self.assertFalse(live["enabled"])
            with urlopen(root+"/",timeout=3) as res:body=res.read().decode()
            self.assertIn("Pilotage maison",body)
            self.assertIn(f'<span id="appVersion">{app.APP_VERSION}</span>',body)
        finally:
            server.shutdown();server.server_close();t.join(3)
            with app.LOCK:app.STATUS.clear();app.STATUS.update(old)

if __name__=="__main__":unittest.main()


class SalonIndependentProbeTest(unittest.TestCase):
    def setUp(self):
        self.rows = snapshot()
        self.decision = h.Decision()
        put(self.rows,h.SALON_PROBE,21.8)
        cold(self.rows,h.SALON,20.3)
        self.weather = {"ghi":80,"sun":20,"outside_30m":4.5}
        substitute = patch.object(h,"environment",return_value=self.weather)
        substitute.start()
        self.addCleanup(substitute.stop)

    def reports(self, start, end):
        for minute in range(start,end+1):
            now = T+minute*60
            advance(self.rows,now)
            report = self.decision.run(self.rows,{},now)
        return report

    def test_representative_comfort_vetoes_isolated_head_and_never_grants_warm_margin(self):
        report = self.reports(0,6)
        self.assertIsNone(report["order"])
        self.assertEqual(report["room_decisions"][h.SALON],"confort_salon_confirme_par_sonde")
        rooms, missing = h.circuit_rooms(self.rows,T+360,report["salon_probe"])
        self.assertIn(h.SALON,missing)
        self.assertFalse(rooms[h.SALON]["vote"])
        self.assertGreater(rooms[h.SALON]["gap"],0)

    def test_two_consistent_cold_sources_allow_a_guarded_local_boost(self):
        self.rows[h.SALON_PROBE]["state"]="20.4"
        early = self.reports(0,6)
        self.assertIsNone(early["order"])
        later = self.reports(7,12)
        self.assertEqual(later["order"]["eid"],h.SALON)
        self.assertEqual(later["order"]["comfort_context"]["source"],"sonde_et_tete")

    def test_stale_after_unresolved_disagreement_survives_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = Path(directory)/"journal.json"
            house = h.Coordinator(journal,None)
            house.step(self.rows,{},T)
            self.assertTrue(house.data["salon_probe_diverged"])
            del self.rows[h.SALON_PROBE]
            advance(self.rows,T+1300)
            resumed = h.Coordinator(journal,None)
            decision = resumed.step(self.rows,{},T+1300)["decision"]
            self.assertEqual(decision["room_decisions"][h.SALON],"sonde_salon_divergence_non_resolue")
            self.assertNotIn("temperature",decision["salon_probe"])
            self.assertNotIn("proposed",decision)
            self.assertEqual(self.rows[h.SALON]["state"],"auto")

    def test_non_measurable_and_indeterminate_do_not_unlock_a_comparable_failed_boost(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = Path(directory)/"journal.json"
            house = h.Coordinator(journal,None)
            eid = "climate.cuisine_2"
            cold(self.rows,eid,20.3)
            order = {"zone":eid,"want":22.}
            previous = {"result":"defavorable","at":T-4*3600,"goal":21.5,
                        "outside":4.5,"supply":52.,"sunlight":h.sunlight(self.weather),
                        "comfort_context":h.boost_context(self.rows,eid,{},T)}
            house.store(learning=house.learn(order,previous))
            for result in ("indetermine","effet_non_mesurable"):
                house.store(learning=house.learn(order,{"result":result,"at":T}))
            resumed = h.Coordinator(journal,None)
            report = resumed.plan(self.rows,{},T)
            self.assertEqual(report["room_decisions"][eid],"essai_precedent_defavorable")
            self.rows[h.PROOF]["attributes"]["zone_c_departure_temp"]=59
            report = resumed.plan(self.rows,{},T)
            self.assertEqual(report["order"]["eid"],eid)

    def test_slowed_cooling_with_a_growing_deficit_remains_unfavorable(self):
        eid = "climate.cuisine_2"
        baseline = {eid:{"goal":21.5,"temperature":20.8,"trend":-1.}}
        order = {"eid":eid,"zone":eid,"before":21.5,"want":22.,"goal":21.5,
                 "baseline":baseline,"comfort_context":h.boost_context(self.rows,eid,{},T)}
        report = {"circuit":{"supply":52.,"outside":4.5},"weather":self.weather}
        trial = h.Trial(order,report,self.rows,T)
        for minute in range(1,15):
            now = T+minute*60
            cold(self.rows,eid,20.8-.2*minute/14)
            advance(self.rows,now)
            outcome, continuous = trial.evaluate(self.rows,report,now,180)
            self.assertTrue(continuous)
        self.assertEqual(outcome["result"],"defavorable")
        self.assertEqual(outcome["reponse_thermique"],"refroidissement_ralenti")
        self.assertFalse(outcome["causalite_confirmee"])
        self.assertGreater(outcome["worst_gap_c"],.7)
