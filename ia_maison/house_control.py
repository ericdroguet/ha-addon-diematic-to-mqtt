"""One coordinator for Meylan. No production writes unless explicitly armed."""
from __future__ import annotations

import collections
import datetime as dt
import gzip
import json
import math
import os
from pathlib import Path
import tempfile
import time
from urllib import request
from zoneinfo import ZoneInfo
from supervised_transport import SupervisedTransport, _safe_opener

PARIS = ZoneInfo("Europe/Paris")
DAYS = ("monday","tuesday","wednesday","thursday","friday","saturday","sunday")
DANFOSS = {f"climate.{slug}":f"select.{slug}_mode" for slug in (
    "entree","cuisine_2","sejour","salon_tv","buanderie","bureau","chambre_adaline",
    "chambre_octave","chambre_invite","chambre_monique","sdb_valeric")}
DANFOSS["climate.cuisine_2"] = "select.cuisine_mode"
EVE = "climate.chambre_radiateurs_eve"
LEAD, FOLLOWER = "climate.eve_thermo_20ebp1701_2", "climate.eve_thermo_20ebp1701"
EVE_PLAN = "schedule.chambre_eve_plages_de_reduction"
EVE_ABSENT = "input_boolean.chambre_absence_16_degc"
EVE_COMFORT = "input_number.chambre_eve_temperature_presence"
EVE_AUTOMATION = "automation.chambre_programme_eve_depuis_home_assistant_prepare_inactif"
DAY = "number.zone_c_temp_day"
HOUSE_MODE, HOUSE_STATE = "select.meylan_house_mode","sensor.meylan_house_state"
PROOF = "sensor.diematic_read_confirmation"
DEPART = "sensor.zone_c_departure_temp"
FLOW = "sensor.wilo_circuit_c_debit_estime"
WILO = "sensor.wilo_circuit_c_"
ROOT = "http://supervisor/core/api"
KEYS = frozenset((*DANFOSS, LEAD, DAY))
BOOST_MINUTES, COOLDOWN_MINUTES = 20, 45
MAX_REPORT = 420

def n(v):
    try:
        x = float(v)
        return x if not isinstance(v,bool) and math.isfinite(x) else None
    except (ValueError,TypeError,OverflowError):
        return None

def stamp(v):
    try:
        t = dt.datetime.fromisoformat(v.replace("Z","+00:00"))
        return t.timestamp() if t.tzinfo is not None else None
    except (AttributeError,ValueError,TypeError,OverflowError):
        return None

def a(row):
    x = row.get("attributes")
    return x if isinstance(x,dict) else {}

def state(rows, eid):
    return rows.get(eid,{}).get("state")

def ctx(row):
    c = row.get("context")
    return c.get("id") if isinstance(c,dict) and isinstance(c.get("id"),str) and c["id"] else None

def fresh(rows,eid,now,age=MAX_REPORT):
    row=rows.get(eid,{})
    t=stamp(row.get("last_reported"))
    return row if t is not None and -5 <= now-t <= age and row.get("state") not in (None,"unknown","unavailable") else {}

def setpoint(row,eid):
    return n(row.get("state") if eid==DAY else a(row).get("temperature"))

def wall_clock(v):
    h,m = map(int,v.split(":"))
    if h==24 and m==0:return 1440
    if not 0<=h<24 or not 0<=m<60:raise ValueError()
    return h*60+m

def window(schedule,now):
    if not isinstance(schedule,dict) or set(schedule)!=set(DAYS):return None
    local=dt.datetime.fromtimestamp(now,PARIS)
    mid=local.replace(hour=0,minute=0,second=0,microsecond=0)
    minute=local.hour*60+local.minute
    try:
        parts=[tuple(wall_clock(piece) for piece in p.split("-")) for p in schedule[DAYS[local.weekday()]]]
        if any(start>=end for start,end in parts) or any(b>=c for (_,b),(c,_) in zip(parts,parts[1:])):return None
        for start,end in parts:
            if start<=minute<end:return (mid+dt.timedelta(minutes=end)).timestamp()
    except (AttributeError,ValueError,TypeError):return None
    return None

def zone_data(rows,now):
    result={}; rejected={"climate.chambre_valeric":"ancien_thermostat_remplace_par_eve_a_ne_pas_commander"}
    for eid,mode in DANFOSS.items():
        r=fresh(rows,eid,now); attr=a(r)
        # Registry anchored to known radiators; detect replacement/missing mode, never treat a split as a radiator.
        expected=n(attr.get("at_home_setpoint")); current=n(attr.get("current_temperature"))
        end=window(attr.get("schedule"),now)
        if state(rows,mode)=="manual" or r.get("state")=="heat":
            rejected[eid]="manuel_preserve";continue
        if not (r.get("state")=="auto" and attr.get("room_state")=="Normal"
                and fresh(rows,mode,now).get("state")=="schedule" and ctx(r)):
            rejected[eid]="mode_ou_mesure_non_confirme";continue
        if end is None or expected is None or not 16<=expected<=23:
            rejected[eid]="hors_confort_programme";continue
        if setpoint(r,eid)!=expected:
            rejected[eid]="consigne_manuelle_ou_derogation";continue
        if current is None or not 10<=current<=31:
            rejected[eid]="temperature_non_confirmee";continue
        result[eid]={"kind":"Danfoss","eid":eid,"t":current,"target":expected,"end":end,
                     "action":attr.get("hvac_action"),"refs":{eid:ctx(r)}}
    group=fresh(rows,EVE,now);lead=fresh(rows,LEAD,now);follower=fresh(rows,FOLLOWER,now)
    transition=stamp(a(rows.get(EVE_PLAN,{})).get("next_event"))
    target=setpoint(group,EVE); temp=n(a(group).get("current_temperature"))
    if (group.get("state")==lead.get("state")==follower.get("state")=="heat"
        and target is not None and 19.5<=target<=23
        and target==setpoint(lead,LEAD)==setpoint(follower,FOLLOWER)==n(state(rows,EVE_COMFORT))
        and state(rows,EVE_ABSENT)=="off"
        and temp is not None and 10<=temp<=31 and ctx(lead) and ctx(follower)
        and state(rows,EVE_PLAN)=="off" and transition is not None and now<transition<=now+86400
        and state(rows,EVE_AUTOMATION)=="on"):
        result[EVE]={"kind":"Ève","eid":LEAD,"t":temp,"target":target,"end":transition,
                     "action":a(group).get("hvac_action"),"refs":{LEAD:ctx(lead),FOLLOWER:ctx(follower)}}
    else:rejected[EVE]="programme_reduit_ou_synchronisation_non_confirmee"
    return result,rejected

def wilo_data(rows,now):
    flow=n(fresh(rows,FLOW,now,120).get("state"))
    # HA MQTT may suppress repeated unchanged diagnostics. The changing life
    # counter and flow are independently required; stale static diagnostics
    # must still be available and are explicitly marked as last known.
    fault=n(state(rows,WILO+"code_defaut_wilo"))
    errors=n(state(rows,WILO+"erreurs_consecutives"))
    watt=n(fresh(rows,WILO+"puissance_electrique",now,120).get("state"))
    mode=n(state(rows,WILO+"mode_regulation_brut"))
    cons=n(state(rows,WILO+"consigne_bus_relative"))
    life=n(fresh(rows,WILO+"compteur_vie_module",now,240).get("state"))
    supply=n(fresh(rows,"sensor.shellyplusuni_c88a7beb1558_temperature_2",now,180).get("state"))
    ret=n(fresh(rows,"sensor.shellyplusuni_c88a7beb1558_temperature",now,180).get("state"))
    delta=None if None in (supply,ret) else supply-ret
    valid = None not in (flow,mode,cons,life,delta) and fault==errors==0 and 0<=flow<=9.5 and -20<=delta<=35
    return {"flow":flow,"watts":watt,"mode":mode,"setpoint":cons,"life":life,"delta":delta,
            "kw":round(1.163*flow*delta,2) if valid else None,"valid":valid,
            "static_diagnostics":"derniers_etats_disponibles_avec_heartbeat" if valid else "non_confirmes"}

def modbus_proof(rows,now):
    r=fresh(rows,PROOF,now,180); p=a(r)
    ts=n(r.get("state"))
    if ts is None or ts!=n(p.get("read_at")) or not -5<=now-ts<=150:return None,None
    return ts,p

def plumbing(rows,now):
    ts,p=modbus_proof(rows,now)
    if ts is None:return None,"lecture_diematic_non_confirmee"
    if p.get("hot_water_pump")!="off":return None,"priorite_ecs_ou_etat_inconnu"
    if p.get("zone_c_pump")!="on":return None,"circulation_non_confirmee"
    supply=n(p.get("zone_c_departure_temp"));outside=n(p.get("ext_temp"))
    if supply is None or not 25<=supply<72:return None,"depart_hors_plage_essai"
    if outside is None or outside<0:return None,"gel_ou_meteo_non_confirmee"
    return {"supply":supply,"outside":outside,"stamp":ts},"ok"

def mode_is_home(rows,now):
    return (fresh(rows,HOUSE_MODE,now).get("state"),fresh(rows,HOUSE_STATE,now).get("state"))==("schedule","at_home")

def environment(clean,now):
    import inertia,thermal
    f=inertia.weather(clean,now,now+1800) or {}
    s=thermal.solar_context(clean)
    return {"outside_30m":f.get("temp"),"ghi":f.get("ghi"),
            "sun":s.get("elevation"),"cloud":s.get("cloud_coverage")}

class Decision:
    def __init__(self):
        self.history=collections.deque(maxlen=150)
    def seed(self,root,now):
        points={}
        for path in sorted(Path(root).glob("obs-*.jsonl.gz"))[-3:]:
            try:
                with gzip.open(path,"rt") as f:
                    for line in f:
                        j=json.loads(line);t=n(j.get("ts"))
                        if t is None or not now-2700<t<now:continue
                        values={}
                        for e in (*DANFOSS,EVE):
                            r=j.get("entities",{}).get(e,{})
                            if r.get("q")!="ok" or n(r.get("age")) is None or not -5<=n(r["age"])<=MAX_REPORT:continue
                            ar=r.get("a",{});temp=n(ar.get("current_temperature"));goal=n(ar.get("temperature"))
                            if None not in (temp,goal) and 10<=temp<=31 and 16<=goal<=23:values[e]=(temp,goal)
                        points[t]=values
            except (OSError,ValueError,KeyError,AttributeError,TypeError):continue
        self.history.extend(sorted(points.items())[-150:])
    def recent(self,e,z,now):
        points=[(t,x[e][0]) for t,x in self.history if t>=now-1500 and e in x and x[e][1]==z["target"]]
        if not points or now-points[-1][0]>180:return None
        tail=[points[-1]]
        for x in reversed(points[:-1]):
            if tail[-1][0]-x[0]>180:break
            tail.append(x)
        if len(tail)<3 or tail[0][0]-tail[-1][0]<240:return None
        return (tail[0][1]-tail[-1][1])*min(3,1800/(tail[0][0]-tail[-1][0]))
    def run(self,rows,clean,now):
        zones,skipped=zone_data(rows,now);hyd=wilo_data(rows,now);wx=environment(clean,now)
        p,reason=plumbing(rows,now)
        report={"zones":zones,"excluded":skipped,"hydraulic":hyd,"weather":wx,"duty":"aucune",
                "reason":reason,"order":None}
        if not mode_is_home(rows,now):report["reason"]="mode_maison_non_confirme";return report
        if p is None:return report
        report["circuit"]=p
        for e,z in zones.items():
            z["gap"]=round(z["target"]-z["t"],2)
            v=self.recent(e,z,now)
            z["slope_30m"]=round(v,2) if v is not None else None
        snapshot={e:(z["t"],z["target"]) for e,z in zones.items()}
        if not self.history or now>self.history[-1][0]:self.history.append((now,snapshot))
        cold=[(e,z) for e,z in zones.items() if z["gap"]>=.45]
        deficit=[(e,z) for e,z in cold if z["action"]=="heating" and z["end"]>now+5*60
                 and ((z["slope_30m"] is not None and z["slope_30m"]<.30) or z["gap"]>=.9)]
        # Avoid starting against a demonstrably rising room; real deficit gets priority over sun forecasts.
        deficit=[(e,z) for e,z in deficit if z["slope_30m"] is None or z["slope_30m"]<max(.35,z["gap"])]
        low_flow=hyd["valid"] and hyd["flow"]<1.3 and hyd["delta"]>=5
        local_trial=bool(deficit and p["supply"]>=43 and (len(cold)<=2 or not low_flow))
        if local_trial:
            e,z=max(deficit,key=lambda q:(q[1]["gap"],q[0]))
            target=min(24,round(z["target"]+.5,1))
            report.update(duty=z["kind"],reason="deficit_local_eau_disponible",
                          order={"zone":e,"eid":z["eid"],"before":z["target"],"want":target,
                                 "refs":z["refs"],"end":min(z["end"]-60,now+BOOST_MINUTES*60),
                                 "goal":z["target"],"start_temp":z["t"]})
            return report
        if len(cold)>=3 and low_flow:
            report.update(duty="Wilo",reason="debit_faible_pour_plusieurs_zones_passerelle_lecture_seule")
            return report
        daytime=8<=dt.datetime.fromtimestamp(now,PARIS).hour<20
        current=setpoint(rows.get(DAY,{}),DAY)
        actual_mode=state(rows,"select.zone_c_mode")
        c_mode=daytime and p["supply"]<58 and current==23 and actual_mode=="AUTO" and bool(ctx(rows.get(DAY,{})))
        # Shared heat may affect non-thermostatic radiators; avoid increasing C solely for a cold room.
        cold_present=[z for _,z in cold if z["action"]=="heating"]
        hot_present=any(z["gap"]<-.35 for z in zones.values())
        outside_fc=n(wx["outside_30m"])
        sun_likely=(n(wx["sun"]) or 0)>0 and (n(wx["ghi"]) or 0)>=180
        target_c=None
        if c_mode and hyd["valid"] and hyd["flow"]>=1.3 and len(cold_present)>=3 and p["supply"]<43 and not hot_present:
            if sum(z["slope_30m"] is not None and z["slope_30m"]<.1 for z in cold_present)>=3:
                target_c=23.5
        # Watch unavailable and scheduled zones, not just the warm subset. Manual zones aren't overwritten.
        coverage=not any(v=="mode_ou_mesure_non_confirme" for v in skipped.values())
        if (c_mode and hyd["valid"] and hyd["flow"]>=1.3 and len(zones)>=5 and coverage and not cold
            and all(z["gap"]<=-.2 and z["slope_30m"] is not None and z["gap"]-z["slope_30m"]<=0 for z in zones.values())
            and outside_fc is not None and (outside_fc>=p["outside"]-.5 or sun_likely)):
            target_c=22.5
        if target_c is not None:
            report.update(duty="Circuit C",reason="besoin_commun_depart_bas" if target_c>23 else "marge_confort_et_meteo",
                      order={"zone":DAY,"eid":DAY,"before":23.,"want":target_c,"refs":{DAY:ctx(rows[DAY])},
                             "end":min(now+BOOST_MINUTES*60,dt.datetime.fromtimestamp(now,PARIS).replace(hour=20,minute=0,second=0,microsecond=0).timestamp()),"goal":None})
        else:report["reason"]="pas_d_action_justifiee"
        return report

class Backend:
    def __init__(self,token,opener=None):
        self.token=token;self.open=opener or _safe_opener();self.guard=SupervisedTransport(token)
    def clear(self):return self.guard.old_regulator_stopped()
    def write(self,eid,target,baseline):
        if eid not in KEYS or type(target) not in (int,float) or not math.isfinite(target):
            raise ValueError("action_non_autorisee")
        if eid==DAY:
            if target not in (22.5,23.,23.5):raise ValueError("plage_circuit")
            service="number/set_value"; field="value"
        else:
            if not (16<=baseline<=23 and baseline<=target<=min(24,baseline+1.5)):raise ValueError("plage_piece")
            service="climate/set_temperature";field="temperature"
        ids=(LEAD,FOLLOWER) if eid==LEAD else (eid,)
        url=ROOT+"/services/"+service
        req=request.Request(url,data=json.dumps({"entity_id":list(ids) if len(ids)>1 else eid,field:target}).encode(),method="POST",
                            headers={"Authorization":"Bearer "+self.token,"Content-Type":"application/json"})
        with self.open(req,timeout=8) as resp:
            if resp.geturl()!=url or resp.getcode()!=200:raise OSError("envoi_non_confirme")
            raw=resp.read(256*1024+1)
        if len(raw)>256*1024:raise ValueError("retour_trop_long")
        entries=json.loads(raw)
        matches=[row for row in entries if isinstance(row,dict) and row.get("entity_id") in ids
                 and setpoint(row,row["entity_id"])==target and ctx(row)] if isinstance(entries,list) else []
        return {r["entity_id"]:ctx(r) for r in matches} if len(matches)==len(ids) and {r["entity_id"] for r in matches}==set(ids) else None

def refs_for(eid):
    return {LEAD,FOLLOWER} if eid==LEAD else {eid}

def ownership(rows,p,now,which,target):
    refs=p.get(which)
    if not isinstance(refs,dict) or set(refs)!=refs_for(p["eid"]):return False
    for e,ident in refs.items():
        r=rows.get(e,{}) if e==DAY else fresh(rows,e,now)
        if not ident or ctx(r)!=ident or setpoint(r,e)!=target:return False
    return True

def same_policy(rows,p,now):
    if not mode_is_home(rows,now):return False
    e=p["eid"]
    if e==DAY:
        return state(rows,"select.zone_c_mode")=="AUTO" and 8<=dt.datetime.fromtimestamp(now,PARIS).hour<20
    if e==LEAD:
        return (state(rows,EVE_PLAN)=="off" and state(rows,EVE_AUTOMATION)=="on" and
                state(rows,EVE_ABSENT)=="off" and n(state(rows,EVE_COMFORT))==p["before"] and
                all(state(rows,id)=="heat" for id in (LEAD,FOLLOWER)))
    r=fresh(rows,e,now); attr=a(r)
    return (r.get("state")=="auto" and attr.get("room_state")=="Normal" and
            fresh(rows,DANFOSS[e],now).get("state")=="schedule" and
            n(attr.get("at_home_setpoint"))==p["before"] and window(attr.get("schedule"),now) is not None)

def validated_record(s):
    if not isinstance(s,dict) or s.get("schema")!=1 or s.get("phase") not in {"idle","pending","active","returning","attention"}:
        return False
    if s["phase"] in {"idle","attention"}:return True
    p=s.get("order")
    if not isinstance(p,dict) or p.get("eid") not in KEYS:return False
    e=p["eid"]; before=n(p.get("before")); want=n(p.get("want"))
    if None in (before,want,n(p.get("end")),n(s.get("sent_at"))):return False
    if e==DAY and (before!=23 or want not in (22.5,23.5)):return False
    if e!=DAY and not (16<=before<=23 and before<want<=min(24,before+1.5)):return False
    keys=refs_for(e)
    for k in ("receipt","owned"):
        refs=s.get(k)
        if refs is not None and (not isinstance(refs,dict) or set(refs)!=keys or not all(isinstance(v,str) and v for v in refs.values())):
            return False
    return s["phase"]!="active" or s.get("owned") is not None

class Coordinator:
    """Persist before I/O, never replay a pending write. Compare HA contexts, not just values."""
    def __init__(self,path,backend,enabled=False,legacy_clear=None):
        self.path=Path(path);self.backend=backend;self.enabled=enabled is True
        self.legacy_clear=legacy_clear or (lambda:True)
        self.decision=Decision();self.last={};self.error=None;self.proof=None;self.resumed=False
        try:
            self.data=json.loads(self.path.read_text())
            if not validated_record(self.data):raise ValueError()
        except FileNotFoundError:self.data={"schema":1,"phase":"idle","cooldown":{},"events":[]}
        except Exception:self.data={"schema":1,"phase":"attention","reason":"journal_illisible_preserve"}
    def seed(self,root,now):self.decision.seed(root,now)
    def store(self,**vals):
        new={**self.data,**vals}
        fd,tmp=tempfile.mkstemp(prefix=".house-",dir=self.path.parent)
        try:
            with os.fdopen(fd,"w") as f:json.dump(new,f,allow_nan=False);f.flush();os.fsync(f.fileno())
            os.replace(tmp,self.path)
            fd=os.open(self.path.parent,os.O_RDONLY)
            try:os.fsync(fd)
            finally:os.close(fd)
            self.data=new
        finally:
            try:os.unlink(tmp)
            except FileNotFoundError:pass
    def mark(self,now,reason,**vals):
        events=list(self.data.get("events",[]))[-39:]
        order=vals.get("order") or self.data.get("order") or {}
        events.append({"at":now,"event":reason,"zone":order.get("zone"),"before":order.get("before"),"want":order.get("want"),"start_temp":order.get("start_temp"),"end_temp":vals.get("end_temp")})
        self.store(reason=reason,events=events,**vals)
    def reply(self):
        # No HA command context IDs are exposed on the dashboard.
        status={k:v for k,v in self.data.items() if k not in {"receipt","owned","order","cooldown"}}
        order=self.data.get("order")
        if order:status["order"]={k:v for k,v in order.items() if k!="refs"}
        public={k:v for k,v in self.last.items() if k not in {"zones","order"}}
        public["zones"]={key:{k:v for k,v in rec.items() if k!="refs"} for key,rec in self.last.get("zones",{}).items()}
        if self.last.get("order"):public["proposed"]={k:v for k,v in self.last["order"].items() if k!="refs"}
        return {"enabled":self.enabled,"session":status,"decision":public,"error":self.error,
                "capabilities":{"Danfoss":"commande","Ève":"commande_zone","Circuit C":"commande_jour",
                                "Wilo":"mesure_et_orientation_pas_de_service_volatil","ECS":"lecture"}}
    def complete(self,p,now,reason,rows):
        old=dict(self.data.get("cooldown",{}));old[p["zone"]]=now
        self.mark(now,reason,phase="idle",order=None,owned=None,receipt=None,cooldown=old,last_completed=now,end_temp=n(a(rows.get(p["zone"],{})).get("current_temperature")))
    def step(self,rows,clean,now,reread=None):
        self.last=self.decision.run(rows,clean,now)
        if not self.enabled:return self.reply()
        try:
            proof,_=modbus_proof(rows,now)
            if proof is None:self.proof=None;self.resumed=False
            elif self.proof is None:self.proof=proof
            elif proof>self.proof:self.resumed=True;self.proof=proof
            elif proof<self.proof:self.resumed=False;self.proof=proof
            self._step(rows,now,reread or (lambda:rows))
        except Exception as e:
            self.error=type(e).__name__
        return self.reply()
    def _step(self,rows,now,reread):
        phase=self.data["phase"];p=self.data.get("order")
        if phase=="attention":return
        if phase in ("pending","returning"):
            wanted=p["want"] if phase=="pending" else p["before"]
            rece=self.data.get("receipt")
            if rece and ownership(rows,{**p,"received":rece},now,"received",wanted):
                if phase=="pending":
                    self.mark(now,"commande_confirmee_dans_ha",phase="active",owned=rece)
                else:self.complete(p,now,"retour_confirme_dans_ha",rows)
            elif now-self.data["sent_at"]>130:
                self.mark(now,"commande_ou_retour_non_attribuable_verifier_manuellement",phase="attention")
            return
        if phase=="active":
            present=[setpoint(rows.get(e,{}),e) for e in refs_for(p["eid"])]
            if all(v==p["before"] for v in present):
                self.complete(p,now,"consigne_initiale_deja_retablie",rows);return
            if any(v is None for v in present):
                if now>=p["end"]:self.mark(now,"retour_impossible_etat_indisponible",phase="attention")
                return
            if not ownership(rows,{**p,"owns":self.data["owned"]},now,"owns",p["want"]):
                self.mark(now,"changement_externe_ou_observation_invalide_aucun_ecrasement",phase="attention");return
            zone=p["zone"];eid=p["eid"]
            r=rows.get(zone,{})
            temp=n(a(r).get("current_temperature"))
            due=(now+60>=p["end"] or not self.last.get("circuit")
                 or (p["goal"] is not None and temp is not None and temp>=p["goal"]-.05))
            if eid==DAY:
                # Restore promptly on comfort loss, heat priorities or changed evidence.
                # A non-base target itself prevents a fresh proposal; don't test that proposal for continued ownership.
                due=due or (p["want"]<23 and any(z.get("gap",0)>.3 for z in self.last.get("zones",{}).values()))
                due=due or (p["want"]>23 and (self.last.get("circuit",{}).get("supply",99)>=58 or not any(z.get("gap",0)>.35 for z in self.last.get("zones",{}).values())))
            if not due:
                start_temp=n(p.get("start_temp"));started=n(p.get("started"))
                # Escalate once only when the room barely responds, water is still
                # available, and at least five minutes remain in the same lease.
                escalated=min(24,round(p["before"]+1.5,1))
                if (eid!=DAY and not p.get("escalated") and start_temp is not None and temp is not None
                    and started is not None and now-started>=8*60 and p["end"]-now>=5*60
                    and p["goal"]-temp>=.4 and temp-start_temp<.15 and escalated>p["want"]
                    and self.last.get("circuit",{}).get("supply",0)>=43
                    and self.legacy_clear() and self.backend.clear()):
                    fresh_rows=reread(); fluid,_=plumbing(fresh_rows,now)
                    if fluid and fluid["supply"]>=43 and same_policy(fresh_rows,p,now) and ownership(fresh_rows,{**p,"owns":self.data["owned"]},now,"owns",p["want"]):
                        pp={**p,"want":escalated,"escalated":True}
                        self.mark(now,"pas_de_reponse_augmentation_locale_bornee",phase="pending",sent_at=now,receipt=None,order=pp)
                        receipt=self.backend.write(eid,escalated,p["before"])
                        if receipt:self.store(receipt=receipt)
                return
            if eid==DAY and not self.resumed and now<p["end"]:return
            if not self.legacy_clear() or not self.backend.clear() or (eid==DAY and not self.resumed):
                self.mark(now,"retour_bloque_verifier_manuellement",phase="attention");return
            fresh_rows=reread()
            if not same_policy(fresh_rows,p,now) or not ownership(fresh_rows,{**p,"owns":self.data["owned"]},now,"owns",p["want"]):
                self.mark(now,"programme_ou_propriete_modifie_aucun_ecrasement",phase="attention");return
            self.mark(now,"intention_retour",phase="returning",sent_at=now,receipt=None)
            receipt=self.backend.write(eid,p["before"],p["before"])
            if receipt:self.store(receipt=receipt)
            return
        p=self.last.get("order")
        if not p or not self.resumed or not self.legacy_clear():return
        if p["end"]<now+300 or now-self.data.get("last_completed",0)<300 or now-self.data.get("cooldown",{}).get(p["zone"],0)<COOLDOWN_MINUTES*60:return
        if not self.backend.clear():return
        fresh_rows=reread()
        fluid,_=plumbing(fresh_rows,now)
        if fluid is None or not same_policy(fresh_rows,p,now):return
        if p["eid"]==DAY and (fluid["supply"]>=58 or (p["want"]>23 and fluid["supply"]>=43)):return
        if not ownership(fresh_rows,p,now,"refs",p["before"]):return
        if p["eid"]!=DAY:
            current=n(a(fresh_rows.get(p["zone"],{})).get("current_temperature"))
            if current is None or p["goal"]-current<.35:return
        self.mark(now,"intention_commande",phase="pending",order={**p,"started":now},sent_at=now,receipt=None)
        receipt=self.backend.write(p["eid"],p["want"],p["before"])
        if receipt:self.store(receipt=receipt)

def legacy_journals_clear(base):
    for name in ("active_control.json","supervised_pilot.json"):
        try:
            data=json.loads((Path(base)/name).read_text())
        except FileNotFoundError:continue
        except (ValueError,OSError):return False
        if not isinstance(data,dict):return False
        if name=="supervised_pilot.json":
            if data.get("schema")!=1 or "current" not in data:return False
            current=data["current"]
            if current is None:continue
            if not isinstance(current,dict) or current.get("phase") not in ("cancelled","restored"):return False
        elif data.get("schema")!=1 or data.get("phase")!="idle":return False
    return True
