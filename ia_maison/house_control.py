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
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo
from hydraulic import fuel_delta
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
ROOM_REPORT_AGE = 20 * 60
MAX_REPORT = 420
MIN_TRIAL_S = 14 * 60
RETRY_AFTER_POOR_S = 3 * 3600
DANFOSS_HISTORY_LIMIT = 24 * 3600
DANFOSS_TELEMETRY = {"current_temperature", "hvac_action"}
DANFOSS_EXTERNAL = "intervention_danfoss_ou_attribution_invalide_aucun_ecrasement"
RECORDER_EXCLUDED_ATTRS = {"attribution", "restored", "supported_features"}
DANFOSS_CAPABILITY_ATTRS = {"hvac_modes", "min_temp", "max_temp", "target_temp_step"}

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
    t=stamp(row.get("last_reported") or row.get("last_updated"))
    return row if t is not None and -5 <= now-t <= age and row.get("state") not in (None,"unknown","unavailable") else {}


def refresh_room_reports(raw, now, token, opener):
    """Recover live HA State report times with one bounded, read-only render."""
    candidates={}
    for row in raw:
        eid=row.get("entity_id")
        if (eid in DANFOSS or eid in (EVE,LEAD,FOLLOWER)) and row.get("state") in ("auto","heat"):
            if ctx(row) and stamp(row.get("last_updated")) is not None and not fresh({eid:row},eid,now,ROOM_REPORT_AGE):
                candidates[eid]=row
    if not candidates:
        return
    template=(
        "{% set result=namespace(rows=[]) %}"
        "{% for eid in "+json.dumps(sorted(candidates))+" %}"
        "{% set s=states[eid] %}"
        "{% if s is not none and s.state not in ['unknown','unavailable'] %}"
        "{% set result.rows=result.rows+[{'entity_id':eid,'state':s.state,"
        "'context':s.context.id,'reported':s.last_reported.isoformat(),"
        "'updated':s.last_updated.isoformat()}] %}"
        "{% endif %}{% endfor %}{{ result.rows | to_json }}"
    )
    url=ROOT+"/template"
    req=request.Request(url,data=json.dumps({"template":template}).encode(),method="POST",
                        headers={"Authorization":"Bearer "+token,"Content-Type":"application/json"})
    try:
        with opener(req,timeout=3) as response:
            if response.geturl()!=url or response.getcode()!=200:
                return
            payload=response.read(32769)
        if len(payload)>32768:
            return
        reports=json.loads(payload)
    except (OSError,ValueError):
        return
    if not isinstance(reports,list):
        return
    for report in reports:
        if not isinstance(report,dict):
            continue
        eid=report.get("entity_id")
        row=candidates.get(eid) if isinstance(eid,str) else None
        if row is None or report.get("state")!=row["state"] or report.get("context")!=ctx(row):
            continue
        updated=stamp(report.get("updated"))
        reported=stamp(report.get("reported"))
        previous=stamp(row.get("last_reported"))
        if (updated is None or reported is None or updated!=stamp(row["last_updated"])
            or reported<updated or not -5<=now-reported<=ROOM_REPORT_AGE
            or previous is not None and reported<=previous):
            continue
        row["last_reported"]=report["reported"]
        row["ia_report_source"]="ha_live_state"


def setpoint(row,eid):
    return n(row.get("state") if eid==DAY else a(row).get("temperature"))

def wall_clock(v):
    h,m = map(int,v.split(":"))
    if h==24 and m==0:return 1440
    if not 0<=h<24 or not 0<=m<60:raise ValueError()
    return h*60+m

def periods_for(schedule, day):
    if not isinstance(schedule,dict) or set(schedule)!=set(DAYS):
        return None
    try:
        parts=[tuple(wall_clock(piece) for piece in p.split("-")) for p in schedule[day]]
        if any(start>=end for start,end in parts) or any(b>=c for (_,b),(c,_) in zip(parts,parts[1:])):return None
        return parts
    except (AttributeError,ValueError,TypeError):
        return None


def window(schedule,now):
    local=dt.datetime.fromtimestamp(now,PARIS)
    mid=local.replace(hour=0,minute=0,second=0,microsecond=0)
    minute=local.hour*60+local.minute
    for start,end in periods_for(schedule,DAYS[local.weekday()]) or ():
        if start<=minute<end:return (mid+dt.timedelta(minutes=end)).timestamp()
    return None

def zone_data(rows,now):
    result={}; rejected={"climate.chambre_valeric":"ancien_thermostat_remplace_par_eve_a_ne_pas_commander"}
    for eid,mode in DANFOSS.items():
        r=fresh(rows,eid,now,ROOM_REPORT_AGE); attr=a(r)
        # Registry anchored to known radiators; detect replacement/missing mode, never treat a split as a radiator.
        expected=n(attr.get("at_home_setpoint")); current=n(attr.get("current_temperature"))
        end=window(attr.get("schedule"),now)
        raw=rows.get(eid,{})
        if state(rows,mode)=="manual" or raw.get("state")=="heat":
            rejected[eid]="manuel_preserve";continue
        if state(rows,mode)!="schedule":
            rejected[eid]="mode_programme_piece_non_confirme";continue
        if raw.get("state") in (None,"unknown","unavailable"):
            rejected[eid]="thermostat_indisponible";continue
        if not r:
            rejected[eid]="rapport_thermostat_trop_ancien_ou_absent";continue
        if not ctx(r):
            rejected[eid]="contexte_thermostat_absent";continue
        if r.get("state")!="auto" or attr.get("room_state")!="Normal":
            rejected[eid]="thermostat_auto_ou_mesure_non_confirme";continue
        if end is None or expected is None or not 16<=expected<=23:
            rejected[eid]="hors_confort_programme";continue
        if setpoint(r,eid)!=expected:
            rejected[eid]="consigne_manuelle_ou_derogation";continue
        if current is None or not 10<=current<=31:
            rejected[eid]="temperature_non_confirmee";continue
        result[eid]={"kind":"Danfoss","eid":eid,"t":current,"target":expected,"end":end,
                     "action":attr.get("hvac_action"),"refs":{eid:ctx(r)},
                     "report_source":r.get("ia_report_source","ha_rest")}
    group=fresh(rows,EVE,now,ROOM_REPORT_AGE)
    lead=fresh(rows,LEAD,now,ROOM_REPORT_AGE);follower=fresh(rows,FOLLOWER,now,ROOM_REPORT_AGE)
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
    r=rows.get(PROOF,{}); p=a(r)
    # The producer's read timestamp is the proof, independently of HA's serialization.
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

def home_blocker(rows):
    # These are policy selectors in the current HA snapshot. Their values can
    # remain unchanged for days; telemetry uses separate deadlines.
    if state(rows,HOUSE_MODE) != "schedule":
        return "mode_maison_hors_programme" if state(rows,HOUSE_MODE) not in (None,"unknown","unavailable") else "mode_maison_indisponible"
    if state(rows,HOUSE_STATE) != "at_home":
        return "maison_hors_presence" if state(rows,HOUSE_STATE) not in (None,"unknown","unavailable") else "presence_maison_indisponible"
    return None

def environment(clean,now):
    import inertia,thermal
    f=inertia.weather(clean,now,now+1800) or {}
    s=thermal.solar_context(clean)
    return {"outside_30m":f.get("temp"),"ghi":f.get("ghi"),
            "sun":s.get("elevation"),"cloud":s.get("cloud_coverage")}

class Decision:
    def __init__(self, poll_seconds=60):
        self.history=collections.deque(maxlen=150)
        self.max_gap=max(180,poll_seconds+30)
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
                            if r.get("q")!="ok" or n(r.get("age")) is None or not -5<=n(r["age"])<=ROOM_REPORT_AGE:continue
                            ar=r.get("a",{});temp=n(ar.get("current_temperature"));goal=n(ar.get("temperature"))
                            if None not in (temp,goal) and 10<=temp<=31 and 16<=goal<=23:values[e]=(temp,goal)
                        points[t]=values
            except (OSError,ValueError,KeyError,AttributeError,TypeError):continue
        self.history.extend(sorted(points.items())[-150:])
    def recent(self, eid, zone, now):
        then = now
        for stamp, readings in reversed(self.history):
            if not 0 <= then-stamp <= self.max_gap or now-stamp > 1500:
                break
            sample = readings.get(eid)
            if sample is None or sample[1] != zone["target"]:
                break
            if now - stamp >= 360:
                return (zone["t"] - sample[0]) * 1800 / (now - stamp)
            then = stamp
        return None

    def run(self, rows, clean, now, learning=None, cooldown=None, *, record=True):
        zones, skipped = zone_data(rows, now)
        hyd, wx = wilo_data(rows, now), environment(clean, now)
        p, reason = plumbing(rows, now)
        report = {"zones":zones,"excluded":skipped,"hydraulic":hyd,"weather":wx,
                  "duty":"aucune","reason":reason,"order":None}
        blocker = home_blocker(rows)
        if blocker or p is None:
            if blocker:
                report["reason"] = blocker
            if record:
                self.history.clear()
            return report
        report["circuit"] = p
        for e,z in zones.items():
            z["gap"]=round(z["target"]-z["t"],2)
            v=self.recent(e,z,now)
            z["slope_30m"]=round(v,2) if v is not None else None
        if record and (not self.history or now>self.history[-1][0]):
            self.history.append((now,{e:(z["t"],z["target"]) for e,z in zones.items()}))
        cold=[(e,z) for e,z in zones.items() if z["gap"]>=.45]
        deficit=[(e,z) for e,z in cold if z["action"]=="heating" and z["end"]>now+5*60
                 and (z["gap"]>=.9 if z["slope_30m"] is None
                      else z["gap"]-max(0,z["slope_30m"])>=.35)]
        deferred = {}

        def available(zone, target, goal):
            if now - float((cooldown or {}).get(zone, float("-inf"))) < COOLDOWN_MINUTES * 60:
                deferred[zone] = "delai_entre_commandes"
                return False
            last = (learning or {}).get(trial_key(zone, target))
            if comparable_failure(last, p, goal, wx, now):
                deferred[zone] = "essai_precedent_defavorable"
                return False
            return True

        low_flow=hyd["valid"] and hyd["flow"]<1.3 and hyd["delta"]>=5
        if cold and hyd["valid"] and hyd["flow"]<=.15:
            report.update(duty="Wilo",reason="circulation_hydraulique_quasi_nulle")
            return report
        local_trial=bool(deficit and p["supply"]>=43 and (len(cold)<=2 or not low_flow))
        eligible = [(e,z) for e,z in deficit
                    if available(e,min(24,round(z["target"]+.5,1)),z["target"])]
        if local_trial and eligible:
            e,z=max(eligible,key=lambda q:(q[1]["gap"],q[0]))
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
        coverage=not any(v in {"mode_programme_piece_non_confirme", "thermostat_auto_ou_mesure_non_confirme",
                               "thermostat_indisponible", "rapport_thermostat_trop_ancien_ou_absent",
                               "contexte_thermostat_absent", "temperature_non_confirmee"}
                         for v in skipped.values())
        manual_cold = False
        for eid,reason in skipped.items():
            if reason!="manuel_preserve":
                continue
            row=fresh(rows,eid,now,ROOM_REPORT_AGE)
            target, temp = setpoint(row,eid), n(a(row).get("current_temperature"))
            if None in (target,temp) or target-temp>.25:
                manual_cold = True
                break
        if (c_mode and hyd["valid"] and hyd["flow"]>=1.3 and len(zones)>=5 and coverage and not cold and not manual_cold
            and all(z["end"]>now+BOOST_MINUTES*60 and z["gap"]<=-.2 and z["slope_30m"] is not None and z["gap"]-z["slope_30m"]<=0 for z in zones.values())
            and outside_fc is not None and (outside_fc>=p["outside"]-.5 or sun_likely)):
            target_c=22.5
        if target_c is not None and available(DAY,target_c,None):
            report.update(duty="Circuit C",reason="besoin_commun_depart_bas" if target_c>23 else "marge_confort_et_meteo",
                      order={"zone":DAY,"eid":DAY,"before":23.,"want":target_c,"refs":{DAY:ctx(rows[DAY])},
                             "end":min(now+BOOST_MINUTES*60,dt.datetime.fromtimestamp(now,PARIS).replace(hour=20,minute=0,second=0,microsecond=0).timestamp()),"goal":None})
        elif deferred:
            report.update(reason="essai_differe", deferred=deferred)
        else:
            report["reason"]="pas_d_action_justifiee"
        return report

class Backend:
    def __init__(self,token,opener=None):
        self.token=token;self.open=opener or _safe_opener();self.guard=SupervisedTransport(token)
    def clear(self):return self.guard.old_regulator_stopped()
    def danfoss_history(self, eid, start, end):
        if eid not in DANFOSS or not 0 < end-start <= DANFOSS_HISTORY_LIMIT:
            return {}
        after, before = (dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat() for t in (start, end))
        ids = (eid, DANFOSS[eid], HOUSE_MODE, HOUSE_STATE)
        query = urlencode({"filter_entity_id": ",".join(ids), "end_time": before,
                           "significant_changes_only": "0"})
        url = ROOT + "/history/period/" + quote(after, safe="") + "?" + query
        req = request.Request(url, headers={"Authorization": "Bearer " + self.token})
        try:
            with self.open(req, timeout=3) as resp:
                if resp.geturl() != url or resp.getcode() != 200:
                    return {}
                raw = resp.read(256 * 1024 + 1)
            groups = json.loads(raw) if len(raw) <= 256 * 1024 else None
        except (OSError, ValueError):
            return {}
        history = {}
        if not isinstance(groups, list):
            return {}
        for group in groups:
            if not isinstance(group, list) or not group or not isinstance(group[0], dict):
                return {}
            entity = group[0].get("entity_id")
            if entity not in ids or entity in history or not all(
                isinstance(row, dict) and row.get("entity_id") == entity for row in group
            ):
                return {}
            history[entity] = group
        return history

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
        if not isinstance(entries,list):
            return None
        # Core returns ordered state-change events in the service call's
        # context. Only the final event for each requested entity qualifies.
        final={}
        for row in entries:
            if isinstance(row,dict) and row.get("entity_id") in ids:
                final[row["entity_id"]]=row
        if set(final)!=set(ids) or any(setpoint(row,e)!=target or not ctx(row) for e,row in final.items()):
            return None
        return {e:ctx(row) for e,row in final.items()}

def refs_for(eid):
    return {LEAD,FOLLOWER} if eid==LEAD else {eid}

def ownership(rows,p,which,target):
    refs=p.get(which)
    if not isinstance(refs,dict) or set(refs)!=refs_for(p["eid"]):return False
    for e,ident in refs.items():
        r=rows.get(e,{})
        if r.get("state") in (None,"unknown","unavailable") or not ident or ctx(r)!=ident or setpoint(r,e)!=target:return False
    return True


def attributed_readback(rows, order, receipt, target, sent_at, now):
    if not ownership(rows,{**order,"received":receipt},"received",target):
        return False
    # In a StateChanged result, the setpoint write changes the state or its
    # attributes. A newer last_reported without last_updated is not that change.
    for eid in receipt:
        updated=stamp(rows[eid].get("last_updated"))
        if updated is None or not sent_at<=updated<=now+5:
            return False
    return True


def unlinked_report(row):
    context = row.get("context")
    return bool(ctx(row) and {"user_id", "parent_id"} <= context.keys()
                and context["user_id"] is None and context["parent_id"] is None)


def state_version(row):
    return (row.get("state"), a(row), stamp(row.get("last_updated") or row.get("last_changed")))


def recorder_attributes_match(recorded, live, capabilities):
    recorded_attrs = a(recorded)
    live_attrs = a(live)
    omitted = RECORDER_EXCLUDED_ATTRS | (capabilities - recorded_attrs.keys())
    return ({key:value for key,value in recorded_attrs.items() if key not in omitted}
            == {key:value for key,value in live_attrs.items() if key not in omitted})


def telemetry_only(previous, current):
    old, new = a(previous), a(current)
    changed = {key for key in old.keys() | new.keys()
               if key not in old or key not in new or old[key] != new[key]}
    return (previous.get("state") == current.get("state")
            and bool(changed) and changed <= DANFOSS_TELEMETRY)


def danfoss_history_blocker(history, rows, order, sent_at, confirmed_at, confirmed_update, now):
    if not history:
        return "recorder_reponse_absente_ou_invalide"
    eid = order["eid"]
    live = rows[eid]
    past = history.get(eid, [])
    for selector in (DANFOSS[eid], HOUSE_MODE, HOUSE_STATE):
        entries = history.get(selector, [])
        current = rows[selector]
        if not entries:
            return "selecteur_absent_du_recorder"
        if len(entries)!=1 or state_version(current)[2] is None or state_version(current)[2]>sent_at:
            return "continuite_selecteur_non_prouvee"
        if entries[0].get("state")!=current.get("state"):
            return "etat_selecteur_non_concordant"
        if not recorder_attributes_match(entries[0],current,{"options"}):
            return "attributs_selecteur_non_concordants"
    versions = [state_version(row)[2] for row in past]
    if not versions:
        return "thermostat_absent_du_recorder"
    if (any(t is None or t > now for t in versions)
        or any(first >= second for first, second in zip(versions, versions[1:]))):
        return "chronologie_recorder_invalide"
    # Legacy journals have the confirmed write context and confirmation time but
    # lack the update timestamp. Require a recorded baseline -> boost transition
    # between dispatch and confirmation, with the same mode and program.
    for i, t in enumerate(versions):
        if not sent_at <= t <= confirmed_at or (confirmed_update is not None and t != confirmed_update):
            continue
        if setpoint(past[i], eid) != order["want"]:
            continue
        if confirmed_update is None:
            if i == 0 or setpoint(past[i-1], eid) != order["before"]:
                return "consigne_initiale_absente_du_recorder"
            before = past[i-1]
            if before.get("state") != past[i].get("state") or any(
                a(before).get(key) != a(past[i]).get(key)
                for key in ("room_state", "schedule", "at_home_setpoint", "away_setpoint")
            ):
                return "programme_modifie_a_la_commande"
        if i==len(past)-1 or versions[-1]!=state_version(live)[2] or past[-1].get("state")!=live.get("state"):
            return "dernier_etat_recorder_non_concordant"
        if not recorder_attributes_match(past[-1],live,DANFOSS_CAPABILITY_ATTRS):
            return "attributs_thermostat_non_concordants"
        if not all(telemetry_only(prev, cur) and ("context" not in cur or unlinked_report(cur))
                   for prev, cur in zip(past[i:], past[i+1:])):
            return "changement_thermostat_non_thermique"
        return None
    return "commande_confirmee_absente_du_recorder"


def confirmed_danfoss_session(data, now):
    p = data.get("order")
    if (not validated_record({**data, "phase": "active"}) or p["eid"] not in DANFOSS
        or p.get("zone") != p["eid"] or data.get("receipt") != data["owned"]):
        return None
    sent = data["sent_at"]
    if not all(type(v) in (float, int) for v in (sent, p["before"], p["want"], p["end"])):
        return None
    if (not sent < p["end"] <= sent + BOOST_MINUTES*60 or sent > now
        or p.get("goal")!=p["before"]
        or ("slot_end" in p and (type(p["slot_end"]) not in (int,float) or not p["end"] < p["slot_end"] <= sent+86400))):
        return None
    events = data.get("events")
    if not isinstance(events, list):
        return None
    for event in reversed(events):
        if not isinstance(event, dict):
            return None
        if event.get("event") in ("intention_retour", "intention_commande"):
            return None
        if event.get("event") == "commande_confirmee_dans_ha":
            at = event.get("at")
            if (type(at) in (float, int) and sent <= at <= now
                and all(event.get(key) == p[key] for key in ("zone", "before", "want"))):
                return at
            return None
    return None


def same_policy(rows,p,now):
    if home_blocker(rows):return False
    e=p["eid"]
    if e==DAY:
        # AUTO and exact ownership still permit restoring our own day setpoint
        # after the daytime window closes. Decision.run limits new excursions.
        return state(rows,"select.zone_c_mode")=="AUTO"
    if e==LEAD:
        return (state(rows,EVE_PLAN)=="off" and state(rows,EVE_AUTOMATION)=="on" and
                state(rows,EVE_ABSENT)=="off" and n(state(rows,EVE_COMFORT))==p["before"] and
                all(state(rows,id)=="heat" for id in (LEAD,FOLLOWER)))
    r=rows.get(e,{}); attr=a(r)
    return (r.get("state")=="auto" and attr.get("room_state")=="Normal" and
            state(rows,DANFOSS[e])=="schedule" and
            n(attr.get("at_home_setpoint"))==p["before"] and window(attr.get("schedule"),now) is not None)

def validated_record(s):
    if not isinstance(s,dict) or s.get("schema")!=1 or s.get("phase") not in {"idle","pending","active","returning","attention"}:
        return False
    for key in ("cooldown","learning"):
        if key in s and not isinstance(s[key],dict):
            return False
    if any(n(t) is None for t in s.get("cooldown",{}).values()):
        return False
    if any(not isinstance(result,dict) or n(result.get("at")) is None
           for result in s.get("learning",{}).values()):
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


def trial_key(zone, target):
    return f"{zone}:{target:.1f}"


def comparable_failure(result, circuit, goal, weather, now):
    if not isinstance(result, dict) or result.get("result") != "defavorable":
        return False
    at, outside, supply = (n(result.get(key)) for key in ("at","outside","supply"))
    return (None not in (at,outside,supply) and 0 <= now-at < RETRY_AFTER_POOR_S
            and result.get("goal") == goal and result.get("sunlight","inconnu") == sunlight(weather)
            and abs(circuit["outside"]-outside) <= 3 and abs(circuit["supply"]-supply) <= 5)


class Trial:
    """Compare a confirmed excursion with its pre-command room trajectories."""
    def __init__(self, order, report, rows, now):
        self.order = order
        self.started = self.last = now
        self.circuit = report["circuit"]
        self.sunlight = sunlight(report["weather"])
        self.fuel = fuel_state(rows,now)
        self.baseline = order["baseline"]
        self.last_room_report = now
        self.room_reports = 0

    def evaluate(self, rows, report, now, max_gap):
        order = self.order
        circuit = report.get("circuit")
        if (circuit is None or not 0 < now-self.last <= max_gap
            or abs(circuit["outside"]-self.circuit["outside"]) > 2
            or sunlight(report["weather"]) != self.sunlight or not same_policy(rows,order,now)):
            return None, False
        elapsed = now-self.started
        local = order["eid"] != DAY
        reduction = not local and order["want"] < order["before"]
        deficits, residuals = [], []
        for eid, initial in self.baseline.items():
            row = fresh(rows,eid,now,ROOM_REPORT_AGE)
            r = a(row)
            t = n(r.get("current_temperature"))
            if t is None or not 10 <= t <= 31:
                return None, False
            if not local and report["zones"].get(eid,{}).get("target") != initial["goal"]:
                return None, False
            if order["eid"] in DANFOSS:
                reported = stamp(row.get("last_reported") or row.get("last_updated"))
                if self.last_room_report < reported <= now:
                    self.last_room_report = reported
                    self.room_reports += 1
            deficits.append(initial["goal"]-t)
            trend = initial["trend"]
            if trend is not None:
                residuals.append(t-initial["temperature"]-max(-1,min(1,trend))*elapsed/1800)
        self.last = now
        if order["eid"] in DANFOSS and self.room_reports<2:
            return None, True
        worst = max(deficits)
        response = sum(residuals)/len(residuals) if residuals else None
        if reduction:
            if worst > .30:
                outcome = "defavorable"
            elif elapsed >= MIN_TRIAL_S:
                outcome = "marge_preservee"
            else:
                return None, True
        elif elapsed >= MIN_TRIAL_S or (local and worst <= .05 and elapsed >= 300):
            if worst <= .05 or response is not None and response >= .15:
                outcome = "amelioration_observee"
            elif elapsed >= MIN_TRIAL_S and worst > .35 and response is not None and response < .10:
                outcome = "defavorable"
            else:
                outcome = "indetermine"
        else:
            return None, True
        return {"result":outcome,"at":now,"goal":order["goal"],"outside":self.circuit["outside"],
                "supply":self.circuit["supply"],"sunlight":self.sunlight,"seconds":elapsed,
                "supply_change_c":round(circuit["supply"]-self.circuit["supply"],2),
                "worst_gap_c":round(worst,2),
                "difference_vs_trend_c":round(response,2) if response is not None else None,
                "fuel_delta_l":fuel_delta(self.fuel,fuel_state(rows,now),elapsed)}, True


def sunlight(weather):
    elevation, ghi = n(weather.get("sun")), n(weather.get("ghi"))
    if elevation is not None and elevation <= 0:
        return "nuit"
    if None in (elevation,ghi):
        return "inconnu"
    return "ensoleille" if ghi >= 180 else "faible"


def fuel_state(rows, now):
    value=n(fresh(rows,"sensor.fioul_suivi_fin_total",now,600).get("state"))
    return value if value is not None and 0<=value<=1e9 else None

class Coordinator:
    """Persist before I/O and never replay a pending write."""
    def __init__(self,path,backend,enabled=False,legacy_clear=None,poll_seconds=60,clock=None):
        self.path=Path(path);self.backend=backend;self.enabled=enabled is True
        self.legacy_clear=legacy_clear or (lambda:True)
        self.decision=Decision(poll_seconds);self.last={};self.error=None;self.proof=None;self.resumed=False
        self.clock=clock
        self.return_lead=max(60,poll_seconds)
        self.confirm_timeout=max(130,poll_seconds+30)
        self.trial=None
        self.post_return_trial=None
        self.live_dispatch=None
        self.wilo_life=None
        self.wilo_advanced_at=None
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
        event={"at":now,"event":reason,"zone":order.get("zone"),"before":order.get("before"),
               "want":order.get("want"),"start_temp":order.get("start_temp"),"end_temp":vals.get("end_temp")}
        if vals.get("last_evaluation"):
            event["evaluation"]=vals["last_evaluation"]["result"]
        events.append(event)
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
        cooldown=dict(self.data.get("cooldown",{}));cooldown[p["zone"]]=now
        learning=dict(self.data.get("learning",{}))
        outcome=self.data.get("trial_outcome") if reason=="retour_confirme_dans_ha" else None
        if p["eid"] in DANFOSS and outcome is None:
            outcome={"result":"effet_non_mesurable","at":now}
            if reason=="retour_confirme_dans_ha" and self.trial is not None:
                # The restoration acknowledgement itself is not a thermal report.
                self.trial.last_room_report=max(self.trial.last_room_report,now)
                self.post_return_trial=(self.trial,now+10*60)
        if outcome:
            if outcome["result"]!="effet_non_mesurable":
                key=trial_key(p["zone"],p["want"])
                learning[key]={**outcome,"zone":p["zone"],"setting":p["want"]}
                learning=dict(sorted(learning.items(),key=lambda item:n(item[1]["at"]))[-64:])
        self.trial=None
        self.mark(now,reason,phase="idle",order=None,owned=None,receipt=None,cooldown=cooldown,
                  last_completed=now,end_temp=n(a(rows.get(p["zone"],{})).get("current_temperature")),
                  trial_outcome=None,learning=learning,last_evaluation=outcome)

    def plan(self,rows,clean,now,*,record=True):
        return self.decision.run(rows,clean,now,self.data.get("learning"),self.data.get("cooldown"),record=record)

    def dispatch(self, order, phase, now, prior, *, trial_outcome=None):
        target=order["want"] if phase=="pending" else order["before"]
        reason="intention_commande" if phase=="pending" else "intention_retour"
        self.post_return_trial=None
        self.mark(now,reason,phase=phase,order=order,sent_at=now,receipt=None,trial_outcome=trial_outcome,
                  confirmed_update=None)
        self.live_dispatch=now
        receipt=self.backend.write(order["eid"],target,order["before"])
        if receipt and all(receipt[e]!=prior[e] for e in receipt):
            self.store(receipt=receipt)
        else:
            self.blocked("service_ha_sans_contexte_attribuable")

    def blocked(self,reason):
        self.last["dispatch_blocker"]=reason

    def danfoss_return(self, rows, now, reread, recovering=False, allow_write=True):
        data = self.data
        order = data["order"]
        eid = order["eid"]
        row = rows.get(eid,{})
        confirmed_at = confirmed_danfoss_session(data,now)
        if confirmed_at is None:
            self.blocked("journal_danfoss_non_attribuable")
            return
        if allow_write and (state(rows,DANFOSS[eid])=="manual" or row.get("state")=="heat"):
            self.mark(now,DANFOSS_EXTERNAL,phase="attention")
            return
        if (home_blocker(rows) or state(rows,DANFOSS[eid])!="schedule" or row.get("state")!="auto"
            or a(row).get("room_state")!="Normal" or a(row).get("restored")):
            self.blocked("programme_danfoss_non_confirme")
            return
        schedule = a(row).get("schedule")
        day = DAYS[dt.datetime.fromtimestamp(now,PARIS).weekday()]
        if periods_for(schedule,day) is None:
            self.blocked("programme_danfoss_non_confirme")
            return
        slot = window(schedule,now)
        original_slot = order.get("slot_end") or window(schedule,data["sent_at"])
        if original_slot is None:
            self.blocked("creneau_danfoss_initial_non_confirme")
            return
        same_slot = now < original_slot and slot == original_slot and n(a(row).get("at_home_setpoint")) == order["before"]
        target = n(a(row).get("at_home_setpoint" if slot is not None else "away_setpoint"))
        version = state_version(row)
        if target is not None and fresh(rows,eid,now,ROOM_REPORT_AGE) and setpoint(row,eid)==target and (
            same_slot or (now>=original_slot and version[2] is not None and version[2]>=original_slot)
        ):
            latest = reread()
            if self.danfoss_snapshot_matches(rows,latest,eid):
                reason = "consigne_initiale_deja_retablie" if same_slot else "consigne_nouveau_creneau_confirmee"
                self.complete(order,now,reason,latest)
            else:
                self.blocked("programme_ou_propriete_modifie_aucun_ecrasement")
            return
        if not allow_write:
            return
        if not same_slot:
            self.blocked("attente_consigne_du_nouveau_creneau")
            return
        if any(state_version(rows[e])[2] is None or state_version(rows[e])[2]>data["sent_at"]
               for e in (DANFOSS[eid],HOUSE_MODE,HOUSE_STATE)):
            self.blocked("politique_danfoss_modifiee_aucun_ecrasement")
            return
        if not fresh(rows,eid,now,ROOM_REPORT_AGE):
            self.blocked("retour_attend_etat_danfoss_disponible")
            return
        owned = ownership(rows,{**order,"owns":data["owned"]},"owns",order["want"])
        if not owned and (setpoint(row,eid)!=order["want"] or not unlinked_report(row)):
            self.mark(now,DANFOSS_EXTERNAL,phase="attention")
            return
        report = fresh(rows,eid,now,ROOM_REPORT_AGE)
        reported = stamp(report.get("last_reported") or report.get("last_updated"))
        temp = n(a(report).get("current_temperature"))
        due = (now+self.return_lead>=order["end"] or not self.last.get("circuit")
               or (reported is not None and reported>confirmed_at and temp is not None
                   and 10<=temp<=31 and temp>=order["goal"]-.05))
        outcome = None
        if self.trial is not None:
            outcome, continuous = self.trial.evaluate(rows,self.last,now,self.decision.max_gap)
            if not continuous:
                self.trial = None
        if not due:
            return
        if not self.legacy_clear() or not self.backend.clear():
            self.blocked("autre_regulateur_ou_journal_actif")
            return
        if not owned:
            history = self.backend.danfoss_history(eid,data["sent_at"]-1,now)
            blocker = danfoss_history_blocker(
                history,rows,order,data["sent_at"],confirmed_at,data.get("confirmed_update"),now)
            if blocker:
                self.last["danfoss_history_blocker"] = blocker
                self.blocked("historique_danfoss_non_probant")
                if not recovering:
                    self.trial = None
                    self.mark(now,self.last["dispatch_blocker"],phase="attention")
                return
        latest = reread()
        now = self.clock() if self.clock else now
        current = latest.get(eid,{})
        if (now<original_slot and fresh(latest,eid,now,ROOM_REPORT_AGE)
            and not self.danfoss_snapshot_matches(rows,latest,eid)
            and (state(latest,DANFOSS[eid])=="manual" or current.get("state")=="heat"
                 or (ctx(current)!=ctx(row) and not unlinked_report(current))
                 or setpoint(current,eid) not in (order["before"],order["want"]))):
            self.mark(now,DANFOSS_EXTERNAL,phase="attention")
            return
        if (now>=original_slot or window(schedule,now)!=original_slot
            or not fresh(latest,eid,now,ROOM_REPORT_AGE)
            or not self.danfoss_snapshot_matches(rows,latest,eid)):
            self.blocked("programme_ou_propriete_modifie_aucun_ecrasement")
            return
        if recovering:
            self.mark(now,"reprise_restitution_danfoss_verifiee")
        self.dispatch(order,"returning",now,{eid:ctx(latest[eid])},trial_outcome=outcome)

    @staticmethod
    def danfoss_snapshot_matches(old, new, eid):
        return all(state_version(old.get(e,{}))==state_version(new.get(e,{}))
                   and old.get(e,{}).get("context")==new.get(e,{}).get("context")
                   for e in (eid,DANFOSS[eid],HOUSE_MODE,HOUSE_STATE))

    def observe_danfoss_after_return(self, rows, now):
        if self.post_return_trial is None:
            return
        trial, until = self.post_return_trial
        order = trial.order
        row = rows.get(order["eid"],{})
        if (now>until or setpoint(row,order["eid"])!=order["before"]
            or (order.get("slot_end") is not None and now>=order["slot_end"])):
            self.post_return_trial = None
            return
        outcome, continuous = trial.evaluate(rows,self.last,now,self.decision.max_gap)
        if outcome:
            self.mark(now,"effet_danfoss_observe_apres_restitution",
                      last_evaluation={**outcome,"apres_restitution":True})
        if outcome or not continuous:
            self.post_return_trial = None

    def step(self,rows,clean,now,reread=None):
        self.last=self.plan(rows,clean,now)
        if not self.enabled:return self.reply()
        try:
            self.error=None
            proof,_=modbus_proof(rows,now)
            if proof is None:self.proof=None;self.resumed=False
            elif self.proof is None:self.proof=proof
            elif proof>self.proof:self.resumed=True;self.proof=proof
            elif proof<self.proof:self.resumed=False;self.proof=proof
            life=self.last["hydraulic"]["life"]
            if life is None or self.wilo_life is None or life < self.wilo_life:
                self.wilo_advanced_at=None
            elif life > self.wilo_life:
                self.wilo_advanced_at=now
            self.wilo_life=life
            self._step(rows,clean,now,reread or (lambda:rows))
        except Exception as e:
            self.error=type(e).__name__
        return self.reply()

    def _step(self,rows,clean,now,reread):
        phase=self.data["phase"];p=self.data.get("order")
        if phase=="attention":
            reason = self.data.get("reason")
            if reason in {
                "changement_externe_ou_observation_invalide_aucun_ecrasement",
                "programme_ou_propriete_modifie_aucun_ecrasement",
                "retour_impossible_etat_indisponible",
                "historique_danfoss_non_probant",
                "reprise_restitution_danfoss_verifiee",
                DANFOSS_EXTERNAL,
            } and confirmed_danfoss_session(self.data,now) is not None:
                self.danfoss_return(rows,now,reread,recovering=True,
                                    allow_write=reason!=DANFOSS_EXTERNAL)
            return
        if phase in ("pending","returning"):
            wanted=p["want"] if phase=="pending" else p["before"]
            rece=self.data.get("receipt")
            sent_at=self.data["sent_at"]
            if rece and attributed_readback(rows,p,rece,wanted,sent_at,now):
                if phase=="pending":
                    self.mark(now,"commande_confirmee_dans_ha",phase="active",owned=rece,
                              confirmed_update=state_version(rows[p["eid"]])[2] if p["eid"] in DANFOSS else None)
                    if (self.live_dispatch==sent_at and now-sent_at<=self.confirm_timeout
                        and self.last.get("circuit") and p.get("baseline")):
                        self.trial=Trial(p,self.last,rows,now)
                else:self.complete(p,now,"retour_confirme_dans_ha",rows)
            elif now-sent_at>self.confirm_timeout:
                self.mark(now,"commande_ou_retour_non_attribuable_verifier_manuellement",phase="attention")
            else:
                self.blocked("confirmation_ha_en_attente" if rece else "service_ha_sans_contexte_attribuable")
            return
        if phase=="active":
            if p["eid"] in DANFOSS:
                self.danfoss_return(rows,now,reread)
                return
            present=[setpoint(rows.get(e,{}),e) for e in refs_for(p["eid"])]
            if all(v==p["before"] for v in present):
                self.complete(p,now,"consigne_initiale_deja_retablie",rows);return
            if any(v is None for v in present):
                if now>=p["end"]:self.mark(now,"retour_impossible_etat_indisponible",phase="attention")
                return
            if not ownership(rows,{**p,"owns":self.data["owned"]},"owns",p["want"]):
                self.mark(now,"changement_externe_ou_observation_invalide_aucun_ecrasement",phase="attention");return
            zone=p["zone"];eid=p["eid"]
            temp=n(a(fresh(rows,zone,now,ROOM_REPORT_AGE)).get("current_temperature"))
            outcome=None
            if self.trial is not None:
                outcome, continuous=self.trial.evaluate(rows,self.last,now,self.decision.max_gap)
                if not continuous:
                    self.trial=None
            due=(now+self.return_lead>=p["end"] or not self.last.get("circuit")
                 or (p["goal"] is not None and temp is not None and temp>=p["goal"]-.05))
            if eid==DAY:
                # Restore promptly on comfort loss, heat priorities or changed evidence.
                # A non-base target itself prevents a fresh proposal; don't test that proposal for continued ownership.
                zones=self.last["zones"]
                due=due or (p["want"]<23 and (
                    any(z.get("gap",0)>.3 for z in zones.values())
                    or any(zones.get(e,{}).get("target")!=baseline["goal"]
                           for e,baseline in (p.get("baseline") or {}).items())))
                due=due or (p["want"]>23 and (self.last.get("circuit",{}).get("supply",99)>=58 or not any(z.get("gap",0)>.35 for z in self.last.get("zones",{}).values())))
            if not due:
                return
            if not self.legacy_clear() or not self.backend.clear():
                self.blocked("autre_regulateur_ou_journal_actif")
                return
            fresh_rows=reread()
            now=self.clock() if self.clock else now
            if not same_policy(fresh_rows,p,now) or not ownership(fresh_rows,{**p,"owns":self.data["owned"]},"owns",p["want"]):
                self.mark(now,"programme_ou_propriete_modifie_aucun_ecrasement",phase="attention");return
            if eid==DAY:
                _, proof=modbus_proof(fresh_rows,now)
                if not proof or proof.get("hot_water_pump")!="off":
                    self.blocked("retour_attend_fin_ecs_et_lecture_diematic")
                    return
            self.dispatch(p,"returning",now,self.data["owned"],trial_outcome=outcome)
            return
        self.observe_danfoss_after_return(rows,now)
        p=self.last.get("order")
        if not p:
            return
        if not self.resumed:
            self.blocked("attente_nouvelle_lecture_diematic")
            return
        if not self.legacy_clear() or not self.backend.clear():
            self.blocked("autre_regulateur_ou_journal_actif")
            return
        if p["eid"]==DAY and (self.wilo_advanced_at is None or not 0<=now-self.wilo_advanced_at<=240):
            self.blocked("attente_compteur_vie_wilo")
            return
        if p["end"]<now+max(300,self.return_lead+60) or now-self.data.get("last_completed",0)<300:
            self.blocked("delai_entre_commandes_ou_fin_du_programme")
            return
        fresh_rows=reread()
        now=self.clock() if self.clock else now
        latest=self.plan(fresh_rows,clean,now,record=False)
        new=latest["order"]
        if (new is None or (new["zone"],new["before"],new["want"],new["refs"])
            != (p["zone"],p["before"],p["want"],p["refs"]) or not same_policy(fresh_rows,p,now)):
            self.blocked("decision_modifiee_a_la_relecture")
            return
        if not ownership(fresh_rows,p,"refs",p["before"]):
            self.blocked("consigne_ou_propriete_modifiee")
            return
        zones=latest["zones"]
        watched=zones if p["eid"]==DAY and p["want"]<p["before"] else (
            {e:z for e,z in zones.items() if z["gap"]>=.45} if p["eid"]==DAY else {p["zone"]:zones[p["zone"]]})
        baseline={e:{"temperature": z["t"], "goal":z["target"], "trend":z["slope_30m"]}
                  for e,z in watched.items()}
        order={**new,"baseline":baseline}
        if new["eid"] in DANFOSS:
            order["slot_end"]=zones[new["zone"]]["end"]
        self.dispatch(order,"pending",now,new["refs"])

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
