"""One coordinator for Meylan. No production writes unless explicitly armed."""
from __future__ import annotations

import collections
import datetime as dt
import gzip
from http.client import HTTPException
import json
import logging
import math
import os
import re
from pathlib import Path
from statistics import median
import tempfile
import time
from urllib import request
from urllib.parse import quote, urlencode
from uuid import uuid4
from zoneinfo import ZoneInfo

from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

from hydraulic import fuel_delta
from thermal import signature
from supervised_transport import SupervisedTransport, _safe_opener
import circuit_c
import boost_learning
import boost_observer
from wilo_flow_proof import FLOW, FLOW_PROOF, FlowProofTracker, read_proof

PARIS = ZoneInfo("Europe/Paris")
DAYS = ("monday","tuesday","wednesday","thursday","friday","saturday","sunday")
DANFOSS = {f"climate.{slug}":f"select.{slug}_mode" for slug in (
    "entree","cuisine_2","sejour","salon_tv","buanderie","bureau","chambre_adaline",
    "chambre_octave","chambre_invite","chambre_monique","sdb_valeric")}
SALON = "climate.salon_tv"
SALON_PROBE = "sensor.salon_tv_eve_room_b9d2_temperature"
PROBE_CONFIRM_SECONDS = 6 * 60
DANFOSS["climate.cuisine_2"] = "select.cuisine_mode"
EVE = "climate.chambre_radiateurs_eve"
LEAD, FOLLOWER = "climate.eve_thermo_20ebp1701_2", "climate.eve_thermo_20ebp1701"
EVE_PLAN = "schedule.chambre_eve_plages_de_reduction"
EVE_ABSENT = "input_boolean.chambre_absence_16_degc"
EVE_COMFORT = "input_number.chambre_eve_temperature_presence"
EVE_AUTOMATION = "automation.chambre_programme_eve_depuis_home_assistant_prepare_inactif"
DAY, NIGHT = circuit_c.DAY, circuit_c.NIGHT
CIRCUIT_SETTINGS = frozenset((DAY, NIGHT))
HOUSE_MODE, HOUSE_STATE = "select.meylan_house_mode","sensor.meylan_house_state"
PROOF = "sensor.diematic_read_confirmation"
DEPART = "sensor.zone_c_departure_temp"
WILO = "sensor.wilo_circuit_c_"
FUEL_TOTAL = "sensor.fioul_suivi_fin_total"
ROOT = "http://supervisor/core/api"
CORE_WEBSOCKET = "ws://supervisor/core/websocket"
KEYS = frozenset((*DANFOSS, LEAD, *CIRCUIT_SETTINGS))
BOOST_MINUTES, COOLDOWN_MINUTES = 20, 45
ROOM_REPORT_AGE = 20 * 60
MAX_REPORT = 420
MIN_TRIAL_S = 14 * 60
RETRY_AFTER_POOR_S = 3 * 3600
DANFOSS_HISTORY_LIMIT = 24 * 3600
DANFOSS_TELEMETRY = {"current_temperature", "hvac_action"}
DANFOSS_EXTERNAL = "intervention_danfoss_ou_attribution_invalide_aucun_ecrasement"
EVE_ALREADY_RESTORED = "consigne_initiale_deja_retablie"
EVE_RECORDER_RECOVERY_S = 5 * 60  # RESTORE only; never extend a boost or replay a write.
EVE_OWNERSHIP_LOST = "propriete_de_la_derogation_eve_perdue"
EVE_REPORTS_MISSING = "retour_eve_etats_indisponibles_ou_perimes"
RECORDER_EXCLUDED_ATTRS = {"attribution", "restored", "supported_features"}
DANFOSS_CAPABILITY_ATTRS = {"hvac_modes", "min_temp", "max_temp", "target_temp_step"}
LOCAL_SEPARATION_SECONDS = 300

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
    if not isinstance(row,dict):
        return {}
    t=stamp(row.get("last_reported") or row.get("last_updated"))
    return row if t is not None and -5 <= now-t <= age and row.get("state") not in (None,"unknown","unavailable") else {}


def refresh_room_reports(raw, now, token, opener, *, quarantined=()):
    """Recover live HA State report times with one bounded, read-only render."""
    candidates={}
    for row in raw:
        eid=row.get("entity_id")
        if (eid in DANFOSS or eid in (EVE,LEAD,FOLLOWER)) and row.get("state") in ("auto","heat"):
            age=MAX_REPORT if eid in quarantined else ROOM_REPORT_AGE
            if ctx(row) and stamp(row.get("last_updated")) is not None and not fresh({eid:row},eid,now,age):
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
    return n(row.get("state") if eid in CIRCUIT_SETTINGS else a(row).get("temperature"))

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

def salon_probe(rows, now, previous, history):
    head = n(a(fresh(rows, SALON, now, ROOM_REPORT_AGE)).get("current_temperature"))
    sensor = fresh(rows, SALON_PROBE, now, ROOM_REPORT_AGE)
    probe = n(sensor.get("state"))
    if not sensor or probe is None or not 10 <= probe <= 31 or a(sensor).get("restored"):
        history.clear()
        return {"diverged":previous.get("diverged",False),"representative":False,"seen":True} if previous or SALON_PROBE in rows else {}
    reported = stamp(sensor.get("last_reported") or sensor.get("last_updated"))
    points = list(history)
    if points and (reported < points[-1][0] or reported-points[-1][0] > ROOM_REPORT_AGE
                   or abs(probe-points[-1][1]) > .6):
        points.clear()
    if not points or reported > points[-1][0]:
        points.append((reported, probe))
    points = [(when, value) for when,value in points if reported-when <= ROOM_REPORT_AGE]
    history.clear()
    history.extend(points)
    stable = (len(points) >= 2 and reported-points[0][0] >= PROBE_CONFIRM_SECONDS
              and max(value for _,value in points)-min(value for _,value in points) <= .6)
    divergence = head is not None and abs(head-probe) > .7
    return {"diverged": divergence or previous.get("diverged",False) and not (stable and head is not None),
            "representative": stable, "temperature": probe, "reported": reported, "seen":True,
            "agrees": head is not None and not divergence}


def salon_boost_blocker(zone, probe, earlier):
    if not probe.get("representative"):
        if probe.get("diverged") or probe.get("seen"):
            return "sonde_salon_divergence_non_resolue"
        return None
    gap = zone["target"]-probe["temperature"]
    if gap <= .15:
        return "confort_salon_confirme_par_sonde"
    if not probe.get("agrees") or gap < .45 or not earlier:
        return "deficit_salon_non_corrobore"
    return None


def wilo_data(rows,now):
    acquisition = read_proof(rows,now)
    # A constant scalar can retain an old HA update time. An FC4 acquisition
    # confirms its value independently. Keep the existing scalar-only status
    # for diagnostics and pre-existing return guards.
    flow = acquisition.value if acquisition else n(fresh(rows,FLOW,now,120).get("state"))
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
    return {"flow":flow,"watts":watt,"mode":mode,"setpoint":cons,"life":life,"delta":delta,"fault":fault,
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
    if p.get("zone_c_pump")=="off":return None,"circulation_c_arretee_par_diematic"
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


def valid_circuit_gate(value):
    return isinstance(value,str) and re.fullmatch(r"[a-f0-9]{32}",value) is not None


def circuit_channel(proof):
    bridge, topic = proof.get("zone_c_bridge"), proof.get("zone_c_command_topic")
    if (isinstance(bridge,dict) and valid_circuit_gate(bridge.get("gate"))
        and isinstance(topic,str) and topic.endswith("/zoneC/verified/set")):
        return bridge, topic
    return {}, None


def circuit_observation(rows, report, config, now):
    p, reason = plumbing(rows, now)
    if p is None:
        return None, reason
    _, proof = modbus_proof(rows, now)
    if proof.get("zone_c_native_regime") != "day":
        return None, "confort_natif_continu_non_confirme"
    schedule = rows.get(config.schedule,{})
    regime = {"on":"day","off":"night"}.get(schedule.get("state"))
    end = stamp(a(schedule).get("next_event"))
    start = stamp(schedule.get("last_changed"))
    if regime is None or start is None or end is None or not start<=now or a(schedule).get("restored"):
        return None, "horaire_diematic_c_non_confirme"
    if regime != "day":
        return None, "horaire_diematic_c_discordant"
    boundary = dt.datetime.fromtimestamp(end, PARIS)
    midnight = boundary.time() == dt.time()
    if not midnight and end <= now:
        return None, "horaire_diematic_c_non_confirme"
    if midnight:
        # Core can split one continuous on block at midnight. Native permanent
        # comfort and the current HA state are checked at every observation.
        end = float("inf")
    if state(rows,HOUSE_MODE)!="schedule" or state(rows,HOUSE_STATE) not in ("at_home","asleep"):
        return None, "mode_maison_hors_regulation_c"
    eid = circuit_c.REGISTERS[regime]
    current = n(proof.get("zone_c_"+regime))
    topic, owners = proof.get("zone_c_command_topic"), proof.get("zone_c_owners")
    bridge, _ = circuit_channel(proof)
    if (not circuit_c.setting(current) or setpoint(rows.get(eid,{}),eid)!=current
        or not isinstance(topic,str) or not topic.endswith("/zoneC/verified/set")
        or not isinstance(owners,dict) or not valid_circuit_gate(bridge.get("gate"))):
        return None, "lecture_consigne_circuit_c_non_concordante"
    water = {"target":n(proof.get("zone_c_target_temp")), "boiler_target":n(proof.get("boiler_target_temp")),
             "boiler_temp":n(proof.get("boiler_temp")),
             "circuit_limit":n(proof.get("zone_c_max_departure")), "boiler_limit":n(proof.get("boiler_max_temp"))}
    if (None in water.values() or not 25<=water["target"]<=95 or not 25<=water["boiler_target"]<=100
        or not 50<=water["circuit_limit"]<=95 or not 50<=water["boiler_limit"]<=95):
        return None, "consignes_eau_ou_limites_non_confirmees"
    hydraulic = report["hydraulic"]
    if (hydraulic.get("fault") or 0)>0:
        return None, "defaut_wilo_signale"
    if not hydraulic["valid"]:
        return None, "distribution_circuit_c_non_confirmee"
    if hydraulic["flow"]<circuit_c.MIN_FLOW:
        return None, "debit_wilo_insuffisant"
    sun = sunlight(report["weather"])
    if sun=="inconnu":
        return None, "ensoleillement_non_confirme"
    return {**p,**water,"eid":eid,"regime":regime,"end":end,"current":current,
            "owner":owners.get(regime),"topic":topic,"sun":sun,"bridge":bridge,
            "signature":(state(rows,HOUSE_MODE),state(rows,HOUSE_STATE)),
            "pump_settings":(hydraulic["mode"],hydraulic["setpoint"])}, "ok"


def circuit_eve_present(rows):
    return any(eid in rows for eid in (EVE,LEAD,FOLLOWER,EVE_PLAN,EVE_AUTOMATION))


def circuit_rooms(rows, now, probe, *, expect_eve=False):
    rooms, missing = {}, []
    local_day = DAYS[dt.datetime.fromtimestamp(now,PARIS).weekday()]
    for eid, mode in DANFOSS.items():
        row = fresh(rows,eid,now,ROOM_REPORT_AGE)
        attrs = a(row)
        schedule = attrs.get("schedule")
        target = setpoint(row,eid)
        goal = n(attrs.get("at_home_setpoint" if window(schedule,now) is not None else "away_setpoint"))
        temp = n(attrs.get("current_temperature"))
        if (row.get("state")!="auto" or state(rows,mode)!="schedule" or attrs.get("room_state")!="Normal"
            or attrs.get("restored") or periods_for(schedule,local_day) is None or goal is None or goal!=target
            or temp is None or not 10<=temp<=31):
            missing.append(eid)
            continue
        vote = eid != SALON
        reported = stamp(row.get("last_reported") or row.get("last_updated"))
        reports = {eid: reported}
        thermal_gaps = {eid:round(goal-temp,2)}
        if eid == SALON:
            vote = probe.get("representative", False) and probe.get("agrees", False)
            if vote:
                # The warmer reading cannot grant extra margin to circuit C.
                temp = min(temp, probe["temperature"])
                reports[SALON_PROBE] = probe["reported"]
                thermal_gaps[SALON_PROBE] = round(goal-probe["temperature"],2)
                reported = min(reported, probe["reported"])
            else:
                missing.append(eid)
        rooms[eid] = {"target":goal,"gap":round(goal-temp,2),"vote":vote,
                      "action":attrs.get("hvac_action"),"reported":reported,"reports":reports,
                      "thermal_gaps":thermal_gaps}
    if expect_eve or circuit_eve_present(rows):
        group, lead, follower = (fresh(rows,eid,now,ROOM_REPORT_AGE) for eid in (EVE,LEAD,FOLLOWER))
        target, temp = setpoint(group,EVE), n(a(group).get("current_temperature"))
        schedule = rows.get(EVE_PLAN,{})
        end = stamp(a(schedule).get("next_event"))
        if (group.get("state")==lead.get("state")==follower.get("state")=="heat"
            and target is not None and 16<=target<=23
            and target==setpoint(lead,LEAD)==setpoint(follower,FOLLOWER)
            and temp is not None and 10<=temp<=31 and end is not None and now<end
            and schedule.get("state") in ("on","off") and state(rows,EVE_AUTOMATION)=="on"
            and state(rows,EVE_ABSENT)=="off"
            and (schedule["state"]=="on" or target==n(state(rows,EVE_COMFORT)))):
            rooms[EVE] = {"target":target,"gap":round(target-temp,2),"vote":True,
                          "action":a(group).get("hvac_action"),
                          "reported":stamp(group.get("last_reported") or group.get("last_updated")),
                          "thermal_gaps":{EVE:round(target-temp,2)},
                          "reports":{eid:stamp(row.get("last_reported") or row.get("last_updated"))
                                     for eid,row in ((EVE,group),(LEAD,lead),(FOLLOWER,follower))}}
        else:
            missing.append(EVE)
    return rooms, missing


class Decision:
    def __init__(self, poll_seconds=60):
        self.history=collections.deque(maxlen=150)
        self.max_gap=max(180,poll_seconds+30)
        self.probe_history = collections.deque()
        self.probe = {}
        self.salon_cold_since = None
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

    @staticmethod
    def boost_duration(policy, slot_seconds):
        # The observer needs the prescribed duration separately from an earlier
        # handback imposed by the schedule or by the thermostat reaching goal.
        minutes = min(policy["minutes"], BOOST_MINUTES)
        if policy["action"] == "lengthen":
            previous = min(policy["previous_minutes"], BOOST_MINUTES)
            if minutes <= previous or minutes * 60 > slot_seconds:
                reason = ("duree_maximale_du_boost_atteinte" if minutes <= previous
                          else "marge_de_creneau_insuffisante_pour_allonger")
                return {**policy, "action":"normal", "minutes":previous, "reason":reason,
                        "model_reason":policy["reason"]}
        return {**policy, "minutes":minutes}

    def run(self, rows, clean, now, learning=None, cooldown=None, *, record=True, quarantined=(), legacy_c=True,
            inhibited_boost_rooms=(), recommend_boost=None, room_gains=None):
        zones, skipped = zone_data(rows, now)
        probe = salon_probe(rows, now, self.probe, self.probe_history if record else self.probe_history.copy())
        salon = zones.get(SALON)
        cold_since = self.salon_cold_since
        if (salon and probe.get("representative") and probe.get("agrees")
            and min(salon["target"]-salon["t"],salon["target"]-probe["temperature"]) >= .45):
            row = rows[SALON]
            head_report = stamp(row.get("last_reported") or row.get("last_updated"))
            if cold_since is None or cold_since[0]!=salon["target"]:
                cold_since = (salon["target"],now,head_report,probe["reported"])
        else:
            cold_since = None
        if record:
            self.probe = probe
            self.salon_cold_since = cold_since
        sustained_cold = (cold_since is not None and now-cold_since[1]>=PROBE_CONFIRM_SECONDS
                          and head_report>cold_since[2] and probe["reported"]>cold_since[3])
        hyd, wx = wilo_data(rows, now), environment(clean, now)
        p, reason = plumbing(rows, now)
        room_decisions = dict(skipped)
        report = {"zones":zones,"excluded":skipped,"hydraulic":hyd,"weather":wx,
                  "duty":"aucune","reason":reason,"order":None,"room_decisions":room_decisions,
                  "salon_probe":probe}
        report["room_gains"] = {zone:room_gains(zone, clean, now, rows) for zone in (*DANFOSS,EVE)} if room_gains else {}
        for z in zones.values():
            z["gap"]=round(z["target"]-z["t"],2)
        blocker = home_blocker(rows)
        if blocker or p is None:
            if blocker:
                report["reason"] = blocker
            room_decisions.update(dict.fromkeys(zones, report["reason"]))
            if record:
                self.history.clear()
            return report
        report["circuit"] = p
        for e,z in zones.items():
            v=self.recent(e,z,now)
            z["slope_30m"]=round(v,2) if v is not None else None
        if record and (not self.history or now>self.history[-1][0]):
            self.history.append((now,{e:(z["t"],z["target"]) for e,z in zones.items()}))
        cold=[(e,z) for e,z in zones.items() if z["gap"]>=.45]
        room_decisions.update(dict.fromkeys(zones, "ecart_sous_le_seuil"))
        deficit = []
        for e,z in cold:
            slope = z["slope_30m"]
            probe_blocker = salon_boost_blocker(
                z, probe, sustained_cold) if e == SALON else None
            if probe_blocker:
                room_decisions[e] = probe_blocker
            elif z["action"] != "heating":
                room_decisions[e] = "pas_de_demande_du_thermostat"
            elif z["end"] <= now+5*60:
                room_decisions[e] = "fin_du_programme_proche"
            elif slope is None and z["gap"] < .9:
                room_decisions[e] = "tendance_non_etablie_et_ecart_insuffisant"
            elif slope is not None and z["gap"]-max(0,slope) < .35:
                room_decisions[e] = "remontee_de_temperature_suffisante"
            else:
                deficit.append((e,z))
        deferred = {}

        def available(zone, target, goal):
            if quarantined and (zone in quarantined or zone not in DANFOSS):
                deferred[zone] = "actionneur_en_quarantaine" if zone in quarantined else "interaction_avec_incident_danfoss"
                return False
            if now - float((cooldown or {}).get(zone, float("-inf"))) < COOLDOWN_MINUTES * 60:
                deferred[zone] = "delai_entre_commandes"
                return False
            last = (learning or {}).get(trial_key(zone, target), {})
            context = boost_context(rows, zone, probe, now)
            if any(comparable_failure(failure, p, goal, wx, now, context)
                   for failure in last.get("failures", [last])):
                deferred[zone] = "essai_precedent_defavorable"
                return False
            return True

        low_flow=hyd["valid"] and hyd["flow"]<1.3 and hyd["delta"]>=5
        if cold and hyd["valid"] and hyd["flow"]<=.15:
            report.update(duty="Wilo",reason="circulation_hydraulique_quasi_nulle")
            room_decisions.update(dict.fromkeys((e for e,_ in cold), report["reason"]))
            return report
        local_trial=bool(deficit and p["supply"]>=43 and (len(cold)<=2 or not low_flow))
        eligible = [(e,z) for e,z in deficit
                    if available(e,min(24,round(z["target"]+.5,1)),z["target"])]
        room_decisions.update(deferred)
        if local_trial and eligible:
            policies = {}
            candidates = []
            for e,z in eligible:
                if e in inhibited_boost_rooms:
                    policy = {"action":"inhibit", "reason":"boost_inhibe_par_configuration",
                              "minutes":0, "pairs":0}
                elif recommend_boost is not None:
                    policy = recommend_boost(report,e)
                else:
                    policy = {"action":"normal", "reason":"politique_nominale",
                              "minutes":BOOST_MINUTES, "pairs":0}
                if policy["action"] in {"avoid","inhibit"}:
                    deferred[e] = room_decisions[e] = policy["reason"]
                else:
                    policy = self.boost_duration(policy, z["end"]-60-now)
                    candidates.append((e,z))
                    room_decisions[e] = "autre_piece_prioritaire"
                policies[e] = policy
            report["boost_policies"] = policies
            if deferred:
                report["deferred"] = deferred
            if not candidates:
                report["reason"] = "boosts_locaux_suspendus"
                return report
            e,z=max(candidates,key=lambda q:(q[1]["gap"],q[0]))
            room_decisions[e] = "correction_locale_proposee"
            target=min(24,round(z["target"]+.5,1))
            policy = policies[e]
            report.update(duty=z["kind"],reason="deficit_local_eau_disponible",
                          order={"zone":e,"eid":z["eid"],"before":z["target"],"want":target,
                                 "refs":z["refs"],"end":min(z["end"]-60,now+policy["minutes"]*60),
                                 "goal":z["target"],"start_temp":z["t"], "boost_policy":policy,
                                 "comfort_context":boost_context(rows,e,probe,now)})
            return report
        if len(cold)>=3 and low_flow:
            report.update(duty="Wilo",reason="debit_faible_pour_plusieurs_zones_passerelle_lecture_seule")
            room_decisions.update(dict.fromkeys((e for e,_ in eligible), report["reason"]))
            return report
        room_decisions.update(dict.fromkeys((e for e,_ in eligible), "depart_trop_bas_pour_correction_locale"))
        if not legacy_c:
            report["reason"] = "pas_d_action_locale_justifiee"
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
            and (not probe or probe.get("representative") and probe.get("agrees")
                 and (salon is None or probe["temperature"] >= salon["target"] + .2))
            and all(z["end"]>now+BOOST_MINUTES*60 and z["gap"]<=-.2 and z["slope_30m"] is not None and z["gap"]-z["slope_30m"]<=0 for z in zones.values())
            and outside_fc is not None and (outside_fc>=p["outside"]-.5 or sun_likely)):
            target_c=22.5
        if target_c is not None and available(DAY,target_c,None):
            report.update(duty="Circuit C",reason="besoin_commun_depart_bas" if target_c>23 else "marge_confort_et_meteo",
                      order={"zone":DAY,"eid":DAY,"before":23.,"want":target_c,"refs":{DAY:ctx(rows[DAY])},
                             "end":min(now+BOOST_MINUTES*60,dt.datetime.fromtimestamp(now,PARIS).replace(hour=20,minute=0,second=0,microsecond=0).timestamp()),"goal":None})
            if target_c > 23:
                room_decisions.update(dict.fromkeys((e for e,_ in eligible), report["reason"]))
        elif deferred:
            report.update(reason="essai_differe", deferred=deferred)
        else:
            report["reason"]="pas_d_action_justifiee"
        return report

class Backend:
    def __init__(self,token,opener=None):
        self.token=token;self.open=opener or _safe_opener();self.guard=SupervisedTransport(token)
        self.danfoss_dispatch = None
    def clear(self):return self.guard.old_regulator_stopped()
    def write_circuit(self, topic, payload):
        if (not isinstance(topic, str) or not topic.endswith("/zoneC/verified/set")
            or any(char in topic for char in ("+", "#", "\x00"))):
            raise ValueError("topic_circuit_non_autorise")
        url = ROOT + "/services/mqtt/publish"
        body = {"topic":topic, "payload":json.dumps(payload), "qos":1, "retain":False}
        req = request.Request(url, data=json.dumps(body).encode(), method="POST",
                              headers={"Authorization":"Bearer "+self.token,"Content-Type":"application/json"})
        with self.open(req, timeout=8) as response:
            if response.geturl()!=url or response.getcode()!=200:
                raise OSError("envoi_circuit_incertain")
    def read_confirmation(self, eid):
        """One short read of Core's cache, immediately after a Danfoss receipt."""
        if eid not in DANFOSS:
            return {}
        url=ROOT+"/states"
        req=request.Request(url,headers={"Authorization":"Bearer "+self.token})
        limit=8*1024**2
        try:
            with self.open(req,timeout=3) as resp:
                if resp.geturl()!=url or resp.getcode()!=200:
                    return {}
                body=resp.read(limit+1)
                if getattr(resp,"length",None):
                    return {}
            entries=json.loads(body) if len(body)<=limit else None
        except (OSError,HTTPException,ValueError):
            return {}
        if not isinstance(entries,list):
            return {}
        wanted=(eid,DANFOSS[eid],HOUSE_MODE,HOUSE_STATE,FUEL_TOTAL)
        return {row["entity_id"]:row for row in entries
                if isinstance(row,dict) and row.get("entity_id") in wanted}

    def danfoss_history(self, eid, start, end):
        if eid not in DANFOSS or not 0 < end-start <= DANFOSS_HISTORY_LIMIT:
            return {}
        return self._recorder_history((eid, DANFOSS[eid], HOUSE_MODE, HOUSE_STATE), start, end)

    def eve_history(self, start, end):
        if not 0 < end-start <= BOOST_MINUTES*60+EVE_RECORDER_RECOVERY_S+2:
            return {}
        return self._recorder_history((LEAD,FOLLOWER), start, end)

    def _recorder_history(self, ids, start, end):
        after, before = (dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat() for t in (start, end))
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
        if eid in CIRCUIT_SETTINGS:
            if eid!=DAY:raise ValueError("utiliser_commande_circuit_verifiee")
            if target not in (22.5,23.,23.5):raise ValueError("plage_circuit")
            service="number/set_value"; field="value"
        else:
            if not (16<=baseline<=23 and baseline<=target<=min(24,baseline+1.5)):raise ValueError("plage_piece")
            service="climate/set_temperature";field="temperature"
        if eid in DANFOSS:
            return self._write_danfoss(eid, target)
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

    def _write_danfoss(self, eid, target):
        # A fresh connection carries exactly one service call. A lost result
        # leaves the persisted intent uncertain and must never trigger a retry.
        self.danfoss_dispatch = "echec_avant_envoi"
        if not self.token:
            return None
        deadline = time.monotonic() + 8
        try:
            with connect(CORE_WEBSOCKET, proxy=None, open_timeout=3,
                         close_timeout=.25, ping_interval=None, max_size=16384) as socket:
                def receive():
                    message = json.loads(socket.recv(timeout=max(0, deadline-time.monotonic())))
                    return message if isinstance(message, dict) else {}

                if receive().get("type") != "auth_required":
                    return None
                socket.send(json.dumps({"type":"auth","access_token":self.token}))
                if receive().get("type") != "auth_ok":
                    return None
                # send() itself can fail after transmitting bytes.
                self.danfoss_dispatch = "envoi_possible_resultat_perdu"
                socket.send(json.dumps({
                    "id":1, "type":"call_service", "domain":"climate",
                    "service":"set_temperature", "target":{"entity_id":eid},
                    "service_data":{"temperature":target},
                }))
                message = receive()
                if (message.get("type") != "result" or type(message.get("id")) is not int
                    or message["id"] != 1):
                    self.danfoss_dispatch = "resultat_non_concordant"
                    return None
                if message.get("success") is not True:
                    self.danfoss_dispatch = "echec_signale_par_core"
                    return None
                result = message.get("result")
                context = ctx(result) if isinstance(result, dict) else None
                self.danfoss_dispatch = "contexte_recu" if context else "resultat_sans_contexte"
                return {eid:context} if context else None
        except (OSError, ValueError, WebSocketException):
            return None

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
    return confirmation_blocker(rows,order,receipt,target,sent_at,now) is None


def confirmation_blocker(rows, order, receipt, target, sent_at, now):
    if not isinstance(receipt,dict) or set(receipt)!=refs_for(order["eid"]) or not all(receipt.values()):
        return "service_ha_sans_contexte_attribuable"
    # In a StateChanged result, the setpoint write changes the state or its
    # attributes. A newer last_reported without last_updated is not that change.
    for eid,expected_context in receipt.items():
        row=rows.get(eid,{})
        if row.get("state") in (None,"unknown","unavailable"):
            return "etat_relecture_ha_indisponible"
        if setpoint(row,eid)!=target:
            return "consigne_relecture_ha_non_concordante"
        if ctx(row)!=expected_context:
            return "contexte_relecture_ha_non_concordant"
        updated=stamp(row.get("last_updated"))
        if updated is None or not sent_at<=updated<=now+5:
            return "date_relecture_ha_hors_commande"
    eid=order["eid"]
    if eid in DANFOSS:
        schedule=a(rows[eid]).get("schedule")
        original_slot=order.get("slot_end") or window(schedule,sent_at)
        selectors=(DANFOSS[eid],HOUSE_MODE,HOUSE_STATE)
        policy_ok = same_policy(rows,order,now)
        if target == order["before"] and state(rows,HOUSE_STATE) == "asleep":
            # The return write has its own receipt. A sleeping house may confirm
            # this write, never the start of a new boost.
            policy_ok = danfoss_schedule(rows,eid,now) == (original_slot,order["before"])
        if (a(rows[eid]).get("restored") or not policy_ok or original_slot!=window(schedule,now)
            or any((updated:=stamp(rows.get(key,{}).get("last_updated"))) is None or updated>sent_at
                   for key in selectors)):
            return "politique_relecture_danfoss_non_concordante"
    return None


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


def danfoss_policy_times(row):
    changed = stamp(row.get("last_changed"))
    updated = stamp(row.get("last_updated"))
    return (changed, updated) if changed is not None and updated is not None and changed<=updated else None


def danfoss_policy_anchor(row, sent_at):
    # The full Recorder query includes the state at start_time (sent_at-1),
    # with a synthetic last_updated at that boundary, at microsecond precision.
    times = danfoss_policy_times(row)
    return bool(times and abs(times[1]-(sent_at-1)) <= 1e-6)


def danfoss_sleep_proven(entries, current, sent_at, confirmed_at, now):
    live = danfoss_policy_times(current)
    if not live or not confirmed_at < live[0] <= live[1] <= now:
        return False
    if len(entries)<2 or entries[0].get("state")!="at_home" or not danfoss_policy_anchor(entries[0],sent_at):
        return False
    # Require the actual state transition, not a later attributes-only row.
    transition, live_update = live
    if danfoss_policy_times(entries[1]) != (transition,transition):
        return False
    previous = sent_at-1
    for entry in entries[1:]:
        times = danfoss_policy_times(entry)
        if (entry.get("state")!="asleep" or not times or times[0]!=transition
            or not previous < times[1] <= live_update):
            return False
        previous = times[1]
    # Permit cosmetic renames only. The final row must still agree with live.
    def without_name(row):
        return {"attributes": {k:v for k,v in a(row).items() if k != "friendly_name"}}

    return (previous == live_update
            and all(recorder_attributes_match(without_name(entry),without_name(current),{"options"})
                    for entry in entries)
            and recorder_attributes_match(entries[-1],current,{"options"}))


def danfoss_history_blocker(history, rows, order, sent_at, confirmed_at, confirmed_update, now, *,
                            sleep_transition=False, directly_owned=False):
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
        if selector == HOUSE_STATE and sleep_transition:
            if not danfoss_sleep_proven(entries,current,sent_at,confirmed_at,now):
                return "transition_nuit_danfoss_non_prouvee"
            continue
        if len(entries)!=1 or state_version(current)[2] is None or state_version(current)[2]>sent_at:
            return "continuite_selecteur_non_prouvee"
        if sleep_transition:
            live_policy = danfoss_policy_times(current)
            if not live_policy or live_policy[1]>sent_at-1+1e-6 or not danfoss_policy_anchor(entries[0],sent_at):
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
        if ((i==len(past)-1 and not directly_owned)
            or versions[-1]!=state_version(live)[2] or past[-1].get("state")!=live.get("state")):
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


def danfoss_schedule(rows, eid, now):
    row = rows.get(eid,{})
    attrs = a(row)
    # For reconciliation only. New boosts still require home_blocker()==None.
    if (state(rows,HOUSE_MODE)!="schedule" or state(rows,HOUSE_STATE) not in ("at_home","asleep")
        or state(rows,DANFOSS[eid])!="schedule" or row.get("state")!="auto"
        or attrs.get("room_state")!="Normal" or attrs.get("restored")):
        return None
    schedule = attrs.get("schedule")
    day = DAYS[dt.datetime.fromtimestamp(now,PARIS).weekday()]
    if periods_for(schedule,day) is None:
        return None
    slot = window(schedule,now)
    return slot, n(attrs.get("at_home_setpoint" if slot is not None else "away_setpoint"))


def scheduled_danfoss_return(rows, order, sent_at, now):
    eid = order["eid"]
    plan = danfoss_schedule(rows,eid,now)
    row = fresh(rows,eid,now,ROOM_REPORT_AGE)
    if plan is None or not row:
        return None
    slot, target = plan
    if target is None or target!=setpoint(row,eid):
        return None
    origin = order.get("slot_end") or window(a(row).get("schedule"),sent_at)
    if origin is None:
        return None
    if now<origin and slot==origin and target==order["before"]:
        return "consigne_initiale_deja_retablie"
    updated = state_version(row)[2]
    if now>=origin and updated is not None and origin<=updated<=now:
        return "consigne_nouveau_creneau_confirmee"
    return None


def danfoss_incident_resolution(rows, order, sent_at, now):
    eid = order["eid"]
    row = fresh(rows,eid,now,ROOM_REPORT_AGE)
    if (row.get("state")=="heat" and state(rows,DANFOSS[eid])=="manual"
        and not a(row).get("restored") and setpoint(row,eid)==order["before"]):
        return "consigne_initiale_retablie_en_mode_manuel"
    return scheduled_danfoss_return(rows,order,sent_at,now)


def isolated_manual_report(rows, eid, before, sent_at, now):
    row = fresh(rows,eid,now,MAX_REPORT)
    attrs = a(row)
    target = setpoint(row,eid)
    if (row.get("state")!="heat" or state(rows,DANFOSS[eid])!="manual" or attrs.get("restored")
        or attrs.get("room_state")!="Normal"
        or target is None or not 16<=target<=before or attrs.get("hvac_action")!="idle"):
        return None
    mode = rows[DANFOSS[eid]]
    mode_at = state_version(mode)[2]
    reported = stamp(row.get("last_reported") or row.get("last_updated"))
    if mode_at is None or reported is None or not sent_at<=mode_at<=reported<=now:
        return None
    return (mode_at,target),reported


def same_policy(rows,p,now):
    if home_blocker(rows):return False
    e=p["eid"]
    if e==DAY:
        # AUTO and exact ownership still permit restoring our own day setpoint
        # after the daytime window closes. Decision.run limits new excursions.
        return state(rows,"select.zone_c_mode")=="AUTO"
    if e==LEAD:
        return eve_program_blocker(rows,p) is None and all(state(rows,id)=="heat" for id in (LEAD,FOLLOWER))
    r=rows.get(e,{}); attr=a(r)
    return (r.get("state")=="auto" and attr.get("room_state")=="Normal" and
            state(rows,DANFOSS[e])=="schedule" and
            n(attr.get("at_home_setpoint"))==p["before"] and window(attr.get("schedule"),now) is not None)


def eve_program_blocker(rows, order):
    if state(rows,EVE_PLAN) != "off":
        return "plage_de_reduction_eve_non_inactive"
    if state(rows,EVE_AUTOMATION) != "on":
        return "automatisation_du_programme_eve_non_active"
    if state(rows,EVE_ABSENT) != "off":
        return "mode_absence_eve_non_inactif"
    if n(state(rows,EVE_COMFORT)) != order["before"]:
        return "cible_de_confort_eve_modifiee"
    return None


def eve_return_status(rows, order, owned, sent_at, now):
    heads = {eid:fresh(rows,eid,now,ROOM_REPORT_AGE) for eid in (LEAD,FOLLOWER)}
    if not all(heads.values()):
        return EVE_REPORTS_MISSING
    if any(row["state"] != "heat" for row in heads.values()):
        return "mode_des_tetes_eve_modifie"
    targets = [setpoint(row,eid) for eid,row in heads.items()]
    if None in targets:
        return EVE_REPORTS_MISSING
    if all(target == order["before"] for target in targets):
        if all((t:=stamp(row.get("last_updated"))) is not None and sent_at<=t<=now+5
               and ctx(row) not in (None,owned[eid]) for eid,row in heads.items()):
            return EVE_ALREADY_RESTORED
        return "retour_eve_deja_retabli_non_confirme"

    # Sleeping forbids a new boost. It still allows relinquishing one already owned.
    if state(rows,HOUSE_MODE) != "schedule" or state(rows,HOUSE_STATE) not in ("at_home","asleep"):
        return "mode_maison_non_compatible_avec_retour_eve"
    blocker = eve_program_blocker(rows,order)
    if blocker is not None:
        return blocker
    transition = stamp(a(rows[EVE_PLAN]).get("next_event"))
    if transition is None:
        return "creneau_local_eve_non_confirme"
    if now>=transition or transition!=order.get("slot_end",transition):
        return "creneau_local_eve_modifie"
    # Program attributes can change the next transition. For the switches and
    # helper, only changes of state matter (for example not last_triggered).
    changes = [stamp(rows[EVE_PLAN].get("last_updated"))]
    changes.extend(stamp(rows[eid].get("last_changed",rows[eid].get("last_updated")))
                   for eid in (EVE_AUTOMATION,EVE_ABSENT,EVE_COMFORT))
    if any(changed is None or changed>sent_at for changed in changes):
        return "continuite_programme_eve_non_confirmee"
    if targets[0]!=targets[1]:
        return "consignes_des_tetes_eve_divergentes"
    if targets[0]!=order["want"]:
        return "consigne_eve_modifiee"
    if not ownership(heads,{**order,"owns":owned},"owns",order["want"]):
        return EVE_OWNERSHIP_LOST
    return None

def eve_telemetry_continuous(history, rows, order, owned, anchors, sent_at, now):
    """Prove continuity from previously attributed updates on both Eve heads.

    Recorder can omit context; the live changed context must be unlinked, and
    every intervening recorded change must be limited to telemetry attributes.
    Equality of the setpoint alone is never sufficient.
    """
    if not isinstance(history, dict) or not isinstance(anchors, dict) or set(anchors)!={LEAD,FOLLOWER}:
        return False
    for eid in (LEAD,FOLLOWER):
        live = rows[eid]
        anchor = n(anchors[eid])
        if anchor is None or not sent_at<=anchor<=now:
            return False
        if ctx(live)==owned[eid]:
            continue
        if not unlinked_report(live):
            return False
        past = history.get(eid,[])
        versions = [state_version(row)[2] for row in past]
        if (not versions or any(t is None or t>now for t in versions)
            or any(t>=u for t,u in zip(versions,versions[1:]))
            or anchor not in versions or versions[-1]!=state_version(live)[2]):
            return False
        start = versions.index(anchor)
        if (start==len(past)-1 or past[start].get("state")!="heat"
            or past[-1].get("state")!=live.get("state") or setpoint(past[start],eid)!=order["want"]
            or (ctx(past[start]) is not None and ctx(past[start])!=owned[eid])
            or not recorder_attributes_match(past[-1],live,DANFOSS_CAPABILITY_ATTRS)):
            return False
        if not all(telemetry_only(prev,cur) and (cur.get("context") is None or unlinked_report(cur))
                   for prev,cur in zip(past[start:],past[start+1:])):
            return False
    return True


def validated_record(s):
    if not isinstance(s,dict) or s.get("schema")!=1 or s.get("phase") not in {"idle","pending","active","returning","attention"}:
        return False
    for key in ("cooldown","learning"):
        if key in s and not isinstance(s[key],dict):
            return False
    if any(key in s and type(s[key]) is not bool
           for key in ("wilo_recovery_pending","circuit_eve_expected")):
        return False
    for key in ("wilo_interrupted_at","wilo_flow_interrupted_at"):
        floor = s.get(key)
        if floor is not None and (type(floor) not in (float,int) or n(floor) is None or floor < 0):
            return False
    if any(n(t) is None for t in s.get("cooldown",{}).values()):
        return False
    if any(not isinstance(result,dict) or n(result.get("at")) is None
           for result in s.get("learning",{}).values()):
        return False
    c_records = s.get("circuit_c", {})
    if not isinstance(c_records,dict) or any(
        regime not in circuit_c.REGISTERS or not isinstance(rec,dict)
        or not circuit_c.setting(rec.get("value")) or not circuit_c.setting(rec.get("fallback"))
        or rec.get("owner") is not None and not valid_circuit_gate(rec["owner"])
        or rec.get("gate") is not None and not valid_circuit_gate(rec["gate"])
        or not isinstance(rec.get("failures", []),list)
        or any(not isinstance(failure,dict) or not circuit_c.setting(failure.get("value"))
               or not isinstance(failure.get("context"),dict) for failure in rec.get("failures", []))
        or type(rec.get("retry_after")) not in (int,float) or n(rec["retry_after"]) is None
        or rec.get("validated") is not None and (
            not isinstance(rec["validated"],dict) or not isinstance(rec["validated"].get("context"),dict)
            or type(rec["validated"].get("water_step")) not in (int,float)
            or n(rec["validated"]["water_step"]) is None
        )
        for regime,rec in c_records.items()
    ):
        return False
    incidents=s.get("danfoss_incidents",{})
    if not isinstance(incidents,dict):
        return False
    for eid,incident in incidents.items():
        if (eid not in DANFOSS or not isinstance(incident,dict)
            or not isinstance(incident.get("reason"),str)
            or n(incident.get("opened_at")) is None
            or not isinstance(incident.get("command"),dict)):
            return False
        command=incident["command"]
        order=command.get("order")
        if not valid_danfoss_incident_command(command) or order["eid"]!=eid:
            return False
        if incident.get("resolved_at") is not None and n(incident["resolved_at"]) is None:
            return False
    if s["phase"] in {"idle","attention"}:return True
    p=s.get("order")
    if not isinstance(p,dict) or p.get("eid") not in KEYS:return False
    e=p["eid"]; before=n(p.get("before")); want=n(p.get("want"))
    if None in (before,want,n(p.get("end")),n(s.get("sent_at"))):return False
    if p.get("adaptive_c"):
        return (circuit_c.REGISTERS.get(p.get("regime"))==e and circuit_c.setting(before)
                and circuit_c.setting(want) and abs(before-want)==.5
                and circuit_c.setting(p.get("fallback")) and isinstance(s.get("circuit_command"),str))
    if e==DAY and (before!=23 or want not in (22.5,23.5)):return False
    if e==NIGHT:return False
    if e!=DAY and not (16<=before<=23 and before<want<=min(24,before+1.5)):return False
    keys=refs_for(e)
    for k in ("receipt","owned"):
        refs=s.get(k)
        if refs is not None and (not isinstance(refs,dict) or set(refs)!=keys or not all(isinstance(v,str) and v for v in refs.values())):
            return False
    return s["phase"]!="active" or s.get("owned") is not None


def valid_danfoss_incident_command(command):
    order=command.get("order")
    if not isinstance(order,dict) or order.get("eid") not in DANFOSS or order.get("zone")!=order["eid"]:
        return False
    before,want,end,sent=(order.get("before"),order.get("want"),order.get("end"),command.get("sent_at"))
    if any(type(value) not in (int,float) or not math.isfinite(value) for value in (before,want,end,sent)):
        return False
    slot=order.get("slot_end")
    return (16<=before<=23 and before<want<=min(24,before+1.5) and order.get("goal")==before
            and end-BOOST_MINUTES*60<=sent<=end+86400
            and (slot is None or type(slot) in (int,float) and end<slot<=end+86400))


def trial_key(zone, target):
    return f"{zone}:{target:.1f}"


def boost_context(rows, zone, probe, now):
    _, proof = modbus_proof(rows,now)
    source = "sonde_et_tete" if zone == SALON and probe.get("representative") else "thermostat"
    return {"source":source, "house":state(rows,HOUSE_STATE),
            "regime":(proof or {}).get("zone_c_native_regime") or state(rows,"select.zone_c_mode")}


def comparable_failure(result, circuit, goal, weather, now, comfort_context):
    if not isinstance(result, dict) or result.get("result") != "defavorable":
        return False
    at, outside, supply = (n(result.get(key)) for key in ("at","outside","supply"))
    context = result.get("comfort_context")
    return (None not in (at,outside,supply) and at <= now
            and (context == comfort_context if context else now-at < RETRY_AFTER_POOR_S)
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
            or sunlight(report["weather"]) != self.sunlight or not same_policy(rows,order,now)
            or order.get("comfort_context") is not None
            and boost_context(rows,order["zone"],report.get("salon_probe",{}),now)!=order["comfort_context"]):
            return None, False
        elapsed = now-self.started
        local = order["eid"] != DAY
        reduction = not local and order["want"] < order["before"]
        deficits, residuals, changes = [], [], []
        for eid, initial in self.baseline.items():
            row = fresh(rows,eid,now,ROOM_REPORT_AGE)
            r = a(row)
            t = n(r.get("current_temperature"))
            if t is None or not 10 <= t <= 31:
                return None, False
            reported = stamp(row.get("last_reported") or row.get("last_updated"))
            if eid == SALON and (order.get("comfort_context") or {}).get("source") == "sonde_et_tete":
                probe = report.get("salon_probe", {})
                if not probe.get("representative") or not probe.get("agrees"):
                    return None, False
                t = probe["temperature"]
                reported = probe["reported"]
            changes.append(t-initial["temperature"])
            if not local and report["zones"].get(eid,{}).get("target") != initial["goal"]:
                return None, False
            if order["eid"] in DANFOSS:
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
            change = min(changes)
            if worst <= .05 or change >= .10 and response is not None and response >= .15:
                outcome = "amelioration_observee"
            elif elapsed >= MIN_TRIAL_S and worst > .35 and (change < -.10 or response is not None and response < .10):
                outcome = "defavorable"
            else:
                outcome = "indetermine"
        else:
            return None, True
        return {"result":outcome,"at":now,"goal":order["goal"],"outside":self.circuit["outside"],
                "supply":self.circuit["supply"],"sunlight":self.sunlight,"seconds":elapsed,
                "supply_change_c":round(circuit["supply"]-self.circuit["supply"],2),
                "worst_gap_c":round(worst,2),
                "comfort_context":order.get("comfort_context"),
                "temperature_change_c":round(min(changes),2),
                "reponse_thermique":("rechauffement_observe" if min(changes) >= .10 else
                                     "refroidissement_ralenti" if min(changes) < 0 and response is not None and response >= .15
                                     else "benefice_causal_non_demontre"),
                "causalite_confirmee":False,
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
    value=n(fresh(rows,FUEL_TOTAL,now,600).get("state"))
    return value if value is not None and 0<=value<=1e9 else None

class Coordinator:
    """Persist before I/O and never replay a pending write."""
    def __init__(self,path,backend,enabled=False,legacy_clear=None,poll_seconds=60,clock=None,adaptive_c=None,stop_c=False,rearm_c="",inhibited_boost_rooms=(),room_gains=None):
        self.path=Path(path);self.backend=backend;self.enabled=enabled is True
        self.legacy_clear=legacy_clear or (lambda:True)
        self.decision=Decision(poll_seconds);self.last={};self.error=None;self.proof=None;self.resumed=False
        self.clock=clock
        self.room_gains = room_gains or (lambda zone, clean, now, rows: (False, "aucun_apport_local_cartographie"))
        local_rooms = {*DANFOSS, EVE}
        if isinstance(inhibited_boost_rooms, (list, tuple)) and all(
            isinstance(room, str) and room in local_rooms for room in inhibited_boost_rooms
        ):
            self.inhibited_boost_rooms = frozenset(inhibited_boost_rooms)
        else:
            # Even with invalid options the coordinator must finish owned returns.
            self.inhibited_boost_rooms = frozenset(local_rooms)
            logging.getLogger(__name__).error("Liste inhibited_boost_rooms invalide, nouveaux boosts locaux suspendus")
        self.return_lead=max(60,poll_seconds)
        self.confirm_timeout=max(130,poll_seconds+30)
        self.trial=None
        self.post_return_trial=None
        self.boost_observer = boost_observer.Observer()
        self.alternative_pilot_enabled = False
        self.live_dispatch=None
        self.wilo_life=None
        self.wilo_advanced_at=None
        self.wilo_life_changed_at=None
        self.wilo_recovery_sample=None
        self.isolation_reports={}
        self.adaptive_c = adaptive_c
        self.stop_c = stop_c is True
        self.rearm_c = rearm_c
        self.circuit_rearm_sample = None
        self.circuit_history = collections.deque(maxlen=400)
        self.circuit_trial = None
        self.circuit_cycles = ()
        try:
            self.data=json.loads(self.path.read_text())
            if not validated_record(self.data):raise ValueError()
        except FileNotFoundError:self.data={"schema":1,"phase":"idle","cooldown":{},"events":[]}
        except Exception:self.data={"schema":1,"phase":"attention","reason":"journal_illisible_preserve"}
        self.boost_journal_dirty = boost_observer.sanitize_journal(self.data, {*DANFOSS,EVE})
        self.wilo_hydraulic_pending=self.data.get("wilo_recovery_pending") is True
        self.wilo_interrupted_at=self.data.get("wilo_interrupted_at")
        self.wilo_pending_at_restart=self.wilo_hydraulic_pending
        self.flow_tracker = FlowProofTracker(self.data.get("wilo_flow_interrupted_at"))
        self.flow_pending_at_restart = self.flow_tracker.interrupted_at is not None
        self.flow_ready = None
        if self.data.get("salon_probe_diverged") is True:
            self.decision.probe = {"diverged":True}
    @staticmethod
    def boost_restriction_applies(rows, report, zone, now, saved, frame):
        if not isinstance(saved, dict):
            return False
        since, until, minutes, goal = (saved.get(key) for key in ("since","until","minutes","goal"))
        if (any(type(v) not in (int,float) or n(v) is None for v in (since,until,minutes,goal))
            or not since <= now < until <= since + 25*3600 or not 16 <= goal <= 23
            or not 0 <= minutes < BOOST_MINUTES or not isinstance(saved.get("signature"), str)
            or re.fullmatch(r"[a-f0-9]{64}",saved["signature"]) is None
            or not isinstance(saved.get("reason"), str) or type(saved.get("pairs")) is not int
            or not 1 <= saved["pairs"] <= 2):
            return False
        room = report["zones"].get(zone)
        row = rows.get(zone, {})
        reported = stamp(row.get("last_reported") or row.get("last_updated"))
        if room and reported is not None and reported >= since:
            if room["end"] != until or room["target"] != saved.get("goal") or room["action"] == "idle":
                return False
        if not frame or frame["at"] < since:
            return True
        c = frame["context"]
        return (frame["comfort"] and c["demand"] and c["goal"] - c["temp"] >= .45 - 1e-8
                and saved["signature"] == signature([frame["guard"], c["gains"]]))

    def record_boost_policies(self, rows, now):
        if self.data.get("reason") == "journal_illisible_preserve":
            return
        policies = self.last.get("boost_policies", {})
        stored = self.data.get("boost_restrictions", {})
        stored = stored if isinstance(stored, dict) else {}
        restrictions = {}
        # An absent start-of-recovery history after a restart is never fresh
        # evidence for a new boost. Keep only a veto or an upper duration bound
        # for this occurrence of the native program, never an old command.
        for zone in {*stored, *policies} & {*DANFOSS, EVE}:
            saved = stored.get(zone)
            policy = policies.get(zone) or {}
            minutes = policy.get("minutes", BOOST_MINUTES)
            learned_limit = (policy.get("action") in ("avoid","shorten","normal")
                             and policy.get("pairs",0) > 0 and 0 <= minutes < BOOST_MINUTES
                             and not policy.get("held_for_recovery"))
            if not saved and not learned_limit:
                continue
            frame = self.boost_frame(rows,self.last,zone,now)
            if self.boost_restriction_applies(rows,self.last,zone,now,saved,frame):
                restrictions[zone] = saved
            if (learned_limit and frame and frame["needs_heat"] and frame["comfort"]
                and (zone not in restrictions or minutes < saved["minutes"])
                and self.boost_observer.context_for_policy(frame,self.data,now) is not None):
                restrictions[zone] = {
                    "since":frame["at"], "until":frame["guard"][-1], "goal":frame["context"]["goal"],
                    "signature":signature([frame["guard"],frame["context"]["gains"]]),
                    "minutes":minutes, "pairs":policy["pairs"], "reason":policy["reason"],
                    "evidence":policy.get("evidence", [])}
        history = self.data.get("boost_policy_changes", [])
        if not isinstance(history, list):
            history = []
        history = [entry for entry in history[-128:] if isinstance(entry, dict)
                   and isinstance(entry.get("zone"), str) and isinstance(entry.get("decision"), dict)]
        latest = {entry["zone"]: entry["decision"] for entry in history}
        changes = []
        for zone, policy in policies.items():
            decision = {key: policy.get(key) for key in ("action", "minutes", "reason", "pairs")}
            if decision != latest.get(zone):
                changes.append({"at": now, "zone": zone, "decision": decision})
        update = {}
        if changes:
            update["boost_policy_changes"] = (history + changes)[-128:]
        if restrictions != stored:
            update["boost_restrictions"] = restrictions
        if update:
            self.store(**update)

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
    def unresolved_incidents(self):
        return {eid:incident for eid,incident in self.data.get("danfoss_incidents",{}).items()
                if incident.get("resolved_at") is None}
    def reply(self):
        # No HA command context IDs are exposed on the dashboard.
        status={k:v for k,v in self.data.items()
                if k not in {"receipt","owned","order","cooldown","danfoss_incidents","circuit_c","circuit_command",
                             "circuit_request", "boost_observations", "boost_episodes", "boost_restrictions"}}
        status["circuit_c"] = {regime:{k:v for k,v in rec.items() if k not in {"owner","gate"}}
                               for regime,rec in self.data.get("circuit_c",{}).items()}
        status["danfoss_incidents"]={eid:{k:v for k,v in incident.items() if k!="command"}
                                     for eid,incident in self.data.get("danfoss_incidents",{}).items()}
        order=self.data.get("order")
        if order:status["order"]={k:v for k,v in order.items() if k not in {"refs","owner","topic","gate","boost_observation_seed"}}
        public={k:v for k,v in self.last.items() if k not in {"zones","order"}}
        public["zones"]={key:{k:v for k,v in rec.items() if k!="refs"} for key,rec in self.last.get("zones",{}).items()}
        proposal = self.last.get("order")
        if proposal:public["proposed"]={k:v for k,v in proposal.items() if k not in {"refs","owner","topic","gate","boost_observation_seed"}}
        rooms = dict(self.last.get("room_decisions",{}))
        phase = self.data["phase"]
        if not self.enabled or phase != "idle":
            reason = "pilotage_desactive" if not self.enabled else "autre_session_de_regulation_en_cours"
            for room,decision in rooms.items():
                if decision in {"correction_locale_proposee","autre_piece_prioritaire","besoin_commun_depart_bas"}:
                    rooms[room] = reason
        if self.enabled and order and order["zone"] in rooms:
            rooms[order["zone"]] = self.last.get("dispatch_blocker") or {
                "pending":"confirmation_ha_en_attente", "active":"derogation_en_cours",
                "returning":"restitution_en_cours", "attention":"verification_manuelle",
            }.get(phase,rooms[order["zone"]])
        elif self.enabled and proposal and proposal["zone"] in rooms and self.last.get("dispatch_blocker"):
            blocker = self.last["dispatch_blocker"]
            rooms[proposal["zone"]] = blocker
            if blocker in {"attente_nouvelle_lecture_diematic","autre_regulateur_ou_journal_actif"}:
                for room,decision in rooms.items():
                    if decision == "autre_piece_prioritaire":
                        rooms[room] = blocker
        circuit = order if order and order.get("eid")==DAY and phase!="idle" else (
            proposal if proposal and proposal.get("eid")==DAY and phase=="idle" else None)
        if circuit:
            # A shared C command has no climate zone of its own. Its existing
            # baseline identifies the rooms followed by the pending/active trial.
            if circuit is order:
                baseline = circuit.get("baseline")
                affected = baseline if isinstance(baseline,dict) else {}
                reason = self.last.get("dispatch_blocker") or {
                    "pending":"confirmation_ha_en_attente", "active":"derogation_en_cours",
                    "returning":"restitution_en_cours", "attention":"verification_manuelle",
                }.get(phase)
            else:
                affected = self.last.get("zones",{}) if circuit["want"]<circuit["before"] else (
                    room for room,decision in self.last.get("room_decisions",{}).items()
                    if decision=="besoin_commun_depart_bas")
                reason = self.last.get("dispatch_blocker")
            if not self.enabled:
                reason = "pilotage_desactive"
            if reason:
                excluded = self.last.get("excluded",{})
                deferred = self.last.get("deferred",{})
                local_deferrals = {"actionneur_en_quarantaine","interaction_avec_incident_danfoss",
                                   "delai_entre_commandes","essai_precedent_defavorable"}
                for room in affected:
                    if (room in rooms and room not in excluded and room not in deferred
                        and self.last.get("room_decisions",{}).get(room) not in local_deferrals):
                        rooms[room] = reason
        public["room_decisions"] = rooms
        return {"enabled":self.enabled,"session":status,"decision":public,"error":self.error,
                "capabilities":{"Danfoss":"commande","Ève":"commande_zone",
                                "Circuit C":"arret_demande" if self.stop_c else "adaptatif_jour" if self.adaptive_c else "commande_jour",
                                "Wilo":"mesure_et_orientation_pas_de_service_volatil","ECS":"lecture"}}
    def boost_frame(self, rows, report, zone, now):
        """One coherent reading, including the native goal while a boost is applied."""
        if home_blocker(rows) or zone not in (*DANFOSS, EVE):
            return None
        order = self.data.get("order") or {}
        phase = self.data["phase"]
        tracking_order = zone == order.get("zone") and phase in ("active", "returning")
        observations = self.data.get("boost_observations")
        track = observations.get(zone, {}) if isinstance(observations,dict) else {}
        water = report.get("circuit")
        hyd = report.get("hydraulic", {})
        acquisition = read_proof(rows, now)
        proof_at, proof = modbus_proof(rows, now)
        regime = (proof or {}).get("zone_c_native_regime")
        gains = report.get("room_gains", {}).get(zone)
        sun = sunlight(report.get("weather", {}))
        if (not water or proof_at is None or proof_at > now or regime not in ("day", "night")
            or acquisition is None or acquisition.value <= .15 or not hyd.get("valid")
            or hyd["delta"] <= 0 or sun == "inconnu"
            or not gains or gains[0] or not isinstance(gains[1], str) or not gains[1]):
            return None
        row = fresh(rows, zone, now, boost_observer.MAX_GAP)
        attrs = a(row)
        if not row or attrs.get("restored"):
            return None
        source = "thermostat"
        temp = n(attrs.get("current_temperature"))
        reports = [stamp(row.get("last_reported") or row.get("last_updated"))]
        if zone in DANFOSS:
            plan = danfoss_schedule(rows, zone, now)
            if plan is None:
                return None
            slot_end, goal = plan
            comfort = slot_end is not None
            if comfort:
                local = dt.datetime.fromtimestamp(now, PARIS)
                minute = local.hour * 60 + local.minute
                intervals = periods_for(attrs["schedule"], DAYS[local.weekday()])
                start, end = next(pair for pair in intervals if pair[0] <= minute < pair[1])
                slot = f"confort_{start}_{end}"
                slot_start = (local.replace(hour=0, minute=0, second=0, microsecond=0)
                              + dt.timedelta(minutes=start)).timestamp()
            else:
                slot, slot_start = "reduit", None
            program = json.dumps(attrs["schedule"], sort_keys=True, separators=(",",":"))
            policy = [DANFOSS[zone], HOUSE_MODE, HOUSE_STATE]
            heads = [zone]
        else:
            schedule = rows.get(EVE_PLAN, {})
            if (state(rows,EVE_AUTOMATION) != "on" or state(rows,EVE_ABSENT) != "off"
                or schedule.get("state") not in ("on","off") or row.get("state") != "heat"):
                return None
            comfort = schedule["state"] == "off"
            goal = n(state(rows, EVE_COMFORT)) if comfort else setpoint(row, zone)
            slot_end = stamp(a(schedule).get("next_event"))
            slot_start = stamp(schedule.get("last_changed"))
            if slot_end is None or slot_end <= now or slot_start is None or slot_start > now:
                return None
            end = dt.datetime.fromtimestamp(slot_end, PARIS)
            slot = f"{schedule['state']}_jusqua_{end.hour}_{end.minute}"
            program = state(rows,EVE_COMFORT)
            policy = [EVE_AUTOMATION, EVE_ABSENT, EVE_COMFORT, HOUSE_MODE, HOUSE_STATE]
            heads = [LEAD, FOLLOWER]
        if (goal is None or not 5 <= goal <= 24 or attrs.get("hvac_action") not in ("heating","idle")
            or any(stamp(rows.get(e,{}).get("last_updated")) is None
                   or stamp(rows[e]["last_updated"]) > now for e in policy)):
            return None
        # Replays may contain HA rows delivered after this observation. Reject
        # them even within the clock-skew tolerance used by the legacy guards.
        used = (*heads, *policy, PROOF, FLOW, FLOW_PROOF, DAY, NIGHT,
                "sensor.shellyplusuni_c88a7beb1558_temperature_2", "sensor.shellyplusuni_c88a7beb1558_temperature",
                *(WILO + key for key in ("code_defaut_wilo", "erreurs_consecutives", "compteur_vie_module",
                                         "mode_regulation_brut", "consigne_bus_relative")))
        if any((stamp(rows[eid].get("last_reported") or rows[eid].get("last_updated")) or 0) > now
               for eid in used if eid in rows):
            return None
        acceptable = {goal}
        if tracking_order:
            acceptable = {order["want"]} if phase == "active" else {goal, order["want"]}
        owned = track.get("owned", {}) if isinstance(track, dict) else {}
        for eid in heads:
            head = fresh(rows, eid, now, ROOM_REPORT_AGE)
            c = head.get("context") or {}
            updated = stamp(head.get("last_updated"))
            own_contexts = {owned.get(eid)}
            if tracking_order and phase == "returning" and setpoint(head,eid) == goal:
                own_contexts.add((self.data.get("receipt") or {}).get(eid))
            if (not ctx(head) or a(head).get("restored") or updated is None or updated > now
                or setpoint(head,eid) not in acceptable
                or (zone == EVE and head.get("state") != "heat")
                or (c.get("user_id") or c.get("parent_id")) and ctx(head) not in own_contexts):
                return None
        if zone == SALON:
            probe = report.get("salon_probe", {})
            if not probe.get("representative") or not probe.get("agrees"):
                return None
            temp = n(probe.get("temperature"))
            reports.append(probe.get("reported"))
            source = "sonde_et_tete"
        if temp is None or not 10 <= temp <= 31 or any(
                t is None or not 0 <= now-t <= boost_observer.MAX_GAP for t in reports):
            return None
        demand = attrs["hvac_action"] == "heating"
        context = {"zone":zone, "goal":goal, "temp":temp, "slot":slot, "source":source,
                   "outside":water["outside"], "supply":water["supply"], "regime":regime,
                   "heat":water["supply"] >= 43, "gains":sun + "/" + gains[1], "demand":demand}
        # Record the observed program, selector revisions and shared heat settings.
        # These private guards never appear in dashboard responses.
        policy_versions = [rows.get(e, {}).get("last_changed") or rows.get(e, {}).get("last_updated")
                           for e in policy]
        shared = [state(rows, DAY), state(rows, NIGHT), hyd["mode"], hyd["setpoint"]]
        continuity = [program, policy_versions, shared, regime, source]
        return {"at":min(reports), "reports":reports, "context":context, "continuity":continuity,
                "guard":[continuity, goal, slot_end], "comfort":comfort, "slot_start":slot_start,
                "needs_heat":demand and context["heat"] and goal-temp >= .45-1e-8}

    def boost_context(self, rows, report, zone, now):
        return self.boost_observer.context_for_policy(self.boost_frame(rows,report,zone,now),
                                                       self.data, now)

    def boost_observation_exclusive(self):
        try:
            return not self.alternative_pilot_enabled and self.legacy_clear() and not self.unresolved_incidents()
        except Exception:
            return False

    def observe_boosts(self, rows, now):
        if self.data.get("reason") == "journal_illisible_preserve":
            return
        phase = self.data["phase"]
        order = self.data.get("order") or {}
        exclusive = self.boost_observation_exclusive()
        idle = phase == "idle" and exclusive
        rooms = (*DANFOSS, EVE)
        frames = {zone: self.boost_frame(rows,self.last,zone,now) if exclusive and (idle or
                  (phase in ("active","returning") and order.get("zone") == zone)) else None
                  for zone in rooms}
        active = self.data.get("boost_observations", {})
        needs_check = any(frame is not None and (zone in active or idle and self.boost_observer.may_start(frame))
                          for zone, frame in frames.items())
        if needs_check:
            try:
                regulator_stopped = self.backend.clear() is True
            except Exception:
                regulator_stopped = False
            if not regulator_stopped:
                frames = dict.fromkeys(rooms)
        changes, closed = self.boost_observer.observe(self.data, frames, now, rooms if idle else ())
        for episode in closed:
            if episode["kind"] == "boost":
                result = boost_learning.assess(episode, changes["boost_episodes"], now)
                changes["last_boost_evaluation"] = {key: result[key] for key in
                                                     ("result","reason","native","boost","boost_start","native_start") if key in result}
                changes["last_boost_evaluation"].update(zone=episode["context"]["zone"], at=now)
        if changes or self.boost_journal_dirty:
            self.store(**changes)
            self.boost_journal_dirty = False

    def recheck_boost_observations(self, rows, clean, now):
        """A last read can invalidate a curve; it cannot start or confirm one."""
        active = self.data.get("boost_observations", {})
        if not active:
            return
        water, _ = plumbing(rows, now)
        report = {**self.last, "circuit":water, "hydraulic":wilo_data(rows,now),
                  "room_gains":{zone:self.room_gains(zone,clean,now,rows) for zone in active},
                  "salon_probe":salon_probe(rows,now,self.decision.probe,self.decision.probe_history.copy())}
        remaining = dict(active)
        history = self.data.get("boost_episodes", [])
        exclusive = self.boost_observation_exclusive()
        for zone, track in active.items():
            frame = self.boost_frame(rows,report,zone,now) if exclusive else None
            if frame is None or not boost_observer.same_conditions(track,frame):
                history = boost_observer.retain(history, boost_observer.finished(
                    remaining.pop(zone), now, "conditions_modifiees_a_la_relecture"))
                self.boost_observer.origins.pop(zone,None)
                self.boost_observer.recent.pop(zone,None)
        if len(remaining) != len(active):
            self.store(boost_observations=remaining, boost_episodes=history)

    def complete(self,p,now,reason,rows):
        cooldown=dict(self.data.get("cooldown",{}));cooldown[p["zone"]]=now
        outcome=self.finish_evaluation(p,now,confirmed=reason=="retour_confirme_dans_ha")
        learning=self.learn(p,outcome)
        self.mark(now,reason,phase="idle",order=None,owned=None,receipt=None,cooldown=cooldown,
                  last_completed=now,end_temp=n(a(rows.get(p["zone"],{})).get("current_temperature")),
                  trial_outcome=None,learning=learning,last_evaluation=outcome,confirmation_blocker=None,
                  **boost_observer.on_return(self.data,p["zone"],now,reason=="retour_confirme_dans_ha"))

    def finish_evaluation(self, order, now, *, confirmed):
        outcome=self.data.get("trial_outcome") if confirmed else None
        if order["eid"] in DANFOSS and outcome is None:
            outcome={"result":"effet_non_mesurable","at":now}
            if confirmed and self.trial is not None:
                # The restoration acknowledgement itself is not a thermal report.
                self.trial.last_room_report=max(self.trial.last_room_report,now)
                self.post_return_trial=(self.trial,now+10*60)
        self.trial=None
        return outcome

    def evaluate_trial(self, rows, now):
        if self.trial is None:
            return None
        outcome, continuous=self.trial.evaluate(rows,self.last,now,self.decision.max_gap)
        if not continuous:
            self.trial=None
        return outcome

    def learn(self, p, outcome):
        learning=dict(self.data.get("learning",{}))
        if outcome and outcome["result"]!="effet_non_mesurable":
            key=trial_key(p["zone"],p["want"])
            previous = learning.get(key,{})
            failures = list(previous.get("failures", [previous] if previous.get("result")=="defavorable" else []))
            if outcome["result"] == "defavorable":
                failures = [failure for failure in failures if not comparable_failure(
                    failure,{"supply":outcome["supply"],"outside":outcome["outside"]},
                    outcome["goal"],self.last.get("weather",{}),outcome["at"],outcome.get("comfort_context"))]
                failures.append(outcome)
            if outcome["result"]!="indetermine" or not failures:
                learning[key]={**outcome,"zone":p["zone"],"setting":p["want"],"failures":failures}
            retained = dict(sorted(learning.items(),key=lambda item:n(item[1]["at"]))[-64:])
            retained.update({key:result for key,result in learning.items()
                             if result.get("failures") or result.get("result")=="defavorable"})
            learning = retained
        return learning

    def plan(self,rows,clean,now,*,record=True):
        def recommend_boost(report, zone):
            policy = boost_learning.recommend(
                self.boost_context(rows, report, zone, now), self.data.get("boost_episodes", []), now,
                default_minutes=BOOST_MINUTES, max_minutes=BOOST_MINUTES)
            stored = self.data.get("boost_restrictions", {})
            saved = stored.get(zone) if isinstance(stored, dict) else None
            if saved:
                frame = self.boost_frame(rows,report,zone,now)
                if self.boost_restriction_applies(rows,report,zone,now,saved,frame):
                    if saved["minutes"] < policy["minutes"]:
                        minutes = saved["minutes"] if frame and frame["at"] >= saved["since"] else 0
                        return {**policy, "action":"shorten" if minutes else "avoid", "minutes":minutes,
                                "reason":saved["reason"] if minutes == saved["minutes"]
                                         else "contexte_de_reprise_a_reconfirmer",
                                "pairs":saved["pairs"], "evidence":saved.get("evidence", []), "held_for_recovery":True}
            return policy

        report = self.decision.run(rows,clean,now,self.data.get("learning"),self.data.get("cooldown"),
                                   record=record,quarantined=self.unresolved_incidents(),
                                   inhibited_boost_rooms=self.inhibited_boost_rooms,recommend_boost=recommend_boost,
                                   room_gains=self.room_gains,
                                   legacy_c=(self.adaptive_c is None and not self.stop_c
                                             and not self.data.get("circuit_c")
                                             and not self.data.get("circuit_operator")))
        if ((report.get("order") or {}).get("eid") in CIRCUIT_SETTINGS and self.flow_ready is None):
            report.update(order=None, duty="aucune", reason="preuve_debit_wilo_non_confirmee")
        if self.adaptive_c and not self.stop_c:
            local_held = report["reason"] == "boosts_locaux_suspendus"
            self.plan_circuit(rows,report,now,record)
            order = report.get("order") or {}
            if local_held and order.get("eid") in CIRCUIT_SETTINGS and not order.get("energy_return"):
                # A deferred local boost cannot free a shared actuator for a
                # new trial. Relinquishing an attributed setting keeps priority.
                report.update(order=None, duty="aucune", reason="boosts_locaux_suspendus")
                report["adaptive_circuit"]["reason"] = "aucun_palier_de_substitution_au_boost_local"
        if self.stop_c:
            report["adaptive_circuit"] = {"reason":"arret_circuit_demande"}
            if (report.get("order") or {}).get("eid") in CIRCUIT_SETTINGS:
                report.update(order=None,duty="aucune",reason="arret_circuit_demande")
        elif self.adaptive_c is False:
            report["adaptive_circuit"] = {"reason":"configuration_circuit_c_adaptatif_invalide"}
        return report

    @property
    def wilo_recovery_pending(self):
        return self.wilo_hydraulic_pending or self.flow_tracker.interrupted_at is not None

    def set_wilo_recovery(self, interrupted_at):
        pending = interrupted_at is not None
        self.wilo_hydraulic_pending = pending
        self.wilo_interrupted_at = interrupted_at
        # Persist entry and exit, even in observation mode. A sustained outage
        # advances the in-memory cutoff without an fsync on every poll.
        if (self.data.get("reason") != "journal_illisible_preserve"
            and (pending != self.data.get("wilo_recovery_pending",False)
                 or pending and self.data.get("wilo_interrupted_at") is None)):
            self.store(wilo_recovery_pending=pending, wilo_interrupted_at=interrupted_at)

    def observe_wilo_counter(self, life, reported_at, now):
        # A fresh HA report of an unchanged counter does not restart its clock.
        stalled = self.wilo_life_changed_at is not None and now-self.wilo_life_changed_at > 240
        reset = life is not None and self.wilo_life is not None and life < self.wilo_life
        if life is None or self.wilo_life is None or reset:
            self.wilo_advanced_at = None
            self.wilo_life_changed_at = reported_at
        elif life > self.wilo_life:
            self.wilo_life_changed_at = reported_at
            self.wilo_advanced_at = reported_at
        self.wilo_life = life
        return reset or stalled

    def rooms_for_circuit(self, rows, now, probe):
        return circuit_rooms(rows,now,probe,expect_eve=self.data.get("circuit_eve_expected") is True)

    def observe_wilo_recovery(self, rows, now, *, qualify=True):
        """Requalify circulation via two distinct readings after an observed gap."""
        if self.wilo_pending_at_restart:
            # The disk marker is the first interruption (or just a boolean in
            # older journals). Later stop observations could have been in RAM.
            self.set_wilo_recovery(max(now,self.wilo_interrupted_at or now))
            self.wilo_pending_at_restart = False
        if self.flow_pending_at_restart or self.wilo_hydraulic_pending and self.flow_tracker.interrupted_at is None:
            self.flow_tracker.interrupt(max(now,self.wilo_interrupted_at or now))
            self.flow_pending_at_restart = False
        proof_at, proof = modbus_proof(rows,now)
        hyd=wilo_data(rows,now)
        life=hyd["life"]
        life_row = fresh(rows,WILO+"compteur_vie_module",now,240)
        life_at = stamp(life_row.get("last_reported") or life_row.get("last_updated"))
        flow_row = fresh(rows,FLOW,now,120)
        raw_proof = read_proof(rows,now)
        flow_at = (raw_proof.acquired_at if raw_proof else
                   stamp(flow_row.get("last_reported") or flow_row.get("last_updated")))
        counter_interrupted = self.observe_wilo_counter(life,life_at,now)
        interrupted = (not proof or proof.get("hot_water_pump")!="off" or proof.get("zone_c_pump")!="on"
                       or not hyd["valid"] or hyd["flow"]<circuit_c.MIN_FLOW or counter_interrupted
                       or a(life_row).get("restored") or a(flow_row).get("restored"))
        self.flow_ready = self.flow_tracker.observe(rows,now,interrupted=interrupted,qualify=qualify,
                                                    timestamps=(proof_at,life_at),evidence=(life,))
        cutoff = self.flow_tracker.interrupted_at
        if ((cutoff is None) != (self.data.get("wilo_flow_interrupted_at") is None)
            and self.data.get("reason")!="journal_illisible_preserve"):
            self.store(wilo_flow_interrupted_at=cutoff)
        if interrupted:
            self.set_wilo_recovery(max(now, proof_at or now, self.wilo_interrupted_at or now))
            self.wilo_recovery_sample = None
            return
        if not self.wilo_hydraulic_pending or not qualify:
            return
        if min(proof_at,life_at,flow_at) <= self.wilo_interrupted_at:
            return
        sample = (proof_at, life, life_at, flow_at)
        prior = self.wilo_recovery_sample
        if prior is None or proof_at-prior[0] > 150:
            self.wilo_recovery_sample = sample
        elif all(value > earlier for value, earlier in zip(sample,prior)):
            self.set_wilo_recovery(None)
            self.wilo_recovery_sample = None

    def plan_circuit(self, rows, report, now, record):
        config = self.adaptive_c
        water, reason = circuit_observation(rows,report,config,now)
        report["adaptive_circuit"] = {"reason":reason}
        status = report["adaptive_circuit"]
        if water is None or self.wilo_hydraulic_pending:
            if water is not None:
                status["reason"]="reprise_wilo_en_attente"
            if record:
                self.circuit_history.clear()
            return
        regime, current, eid = water["regime"], water["current"], water["eid"]
        saved = self.data.get("circuit_c",{}).get(regime,{})
        fallback = config.fallback(regime)
        rooms, missing = self.rooms_for_circuit(rows,now,report["salon_probe"])
        goals = {room:v["target"] for room,v in rooms.items()}
        context = circuit_c.context(water,goals,config)
        key = (current,water["owner"],water["bridge"]["gate"],
               {k:v for k,v in context.items() if k != "outside"},tuple(missing))
        history = self.circuit_history
        if record and self.flow_ready is None:
            history.clear()
        elif record:
            if history and (key!=history[-1][1] or not 0<now-history[-1][0]<=self.decision.max_gap
                            or abs(water["outside"]-history[0][2])>2):
                history.clear()
            history.append((now,key,water["outside"],rooms,water["stamp"],water["target"],water["supply"]))
        last_trial = saved.get("validated")
        attributed_trial = (last_trial if last_trial and last_trial.get("value") == current
                            and last_trial.get("at",0) >= saved.get("rearmed_at",0)
                            and saved.get("owner") and saved["owner"] == water["owner"] else None)
        validated = (attributed_trial if attributed_trial and not attributed_trial.get("comparison_interrupted")
                     and circuit_c.comparable(attributed_trial.get("context"),context) else None)
        gaps = {room:v["gap"] for room,v in rooms.items()}
        comfortable = bool(gaps) and not missing and all(-.5 <= gap <= .30 for gap in gaps.values())
        upper = circuit_c.upper_bound(config,water,current,validated)
        status.update(regime=regime,current=current,upper=upper,minimum=config.minimum,
                      fallback=fallback,water_headroom_c=round(circuit_c.headroom(water),2),rooms_missing=missing,
                      last_trial_at=last_trial.get("at") if last_trial else None,
                      comfort="confirme" if validated and comfortable else "a_reevaluer",
                      energy=validated.get("energy") if validated else None)
        if (water["bridge"].get("state")!="ready" or current!=saved.get("value",fallback)
            or water["owner"]!=saved.get("owner") or saved.get("gate",water["bridge"]["gate"])!=water["bridge"]["gate"]
            or fallback!=saved.get("fallback",fallback) or not config.minimum<=current<=config.maximum):
            status.update(reason="consigne_externe_ou_preuve_circuit_perdue",
                          rearm_gate=water["bridge"]["gate"])
            return
        pending = self.data.get("order") or {}
        if (self.data["phase"]=="attention" and pending.get("adaptive_c")
            and pending.get("gate")!=water["bridge"]["gate"]):
            status.update(reason="coupure_pont_rearmement_circuit_requis",
                          rearm_gate=water["bridge"]["gate"])
            return
        if self.unresolved_incidents() or (now<saved.get("retry_after",0)
            and (saved.get("retry_context") is None or circuit_c.comparable(saved["retry_context"],context))):
            status["reason"] = "incident_ou_delai_entre_paliers"
            return
        if len(rooms)<circuit_c.MIN_ROOMS or now+circuit_c.PROBE_SECONDS+self.confirm_timeout+2*self.return_lead>=water["end"]:
            status["reason"] = "couverture_pieces_ou_fin_du_regime"
            return
        if abs(water["target"]-water["supply"])>circuit_c.FOLLOW_ERROR:
            status["reason"] = "depart_c_ne_suit_pas_sa_consigne"
            return
        if validated and validated.get("delayed_reversal"):
            previous_value = validated.get("previous_value")
            if (not water["owner"] or previous_value != current + .5 or previous_value > upper
                or missing or any(room["gap"] < -.5 for room in rooms.values())):
                status["reason"] = "repli_energie_attend_propriete_couverture_et_marge"
                return
            if report["order"] is not None:
                status["reason"] = "repli_energie_differe_correction_locale_prioritaire"
                return
            status["reason"] = "repli_energie_defavorable_differee"
            report.update(duty="Circuit C", reason=status["reason"],
                          order={"adaptive_c":True,"energy_return":True,"zone":eid,"eid":eid,
                                 "before":current,"want":previous_value,"regime":regime,
                                 "owner":water["owner"],"topic":water["topic"],"gate":water["bridge"]["gate"],
                                 "context":context,"fallback":fallback,"goals":goals,"votes":[],
                                 "end":min(water["end"]-self.return_lead,now+circuit_c.MAX_TRIAL_SECONDS)})
            return
        if self.flow_ready is None:
            status["reason"] = "preuve_debit_wilo_non_confirmee"
            return
        if not history or key!=history[-1][1]:
            return
        start = max(history[0][0],self.data.get("last_completed",0))
        previous_result = saved.get("validated") or {}
        new_reference = (previous_result.get("energy") == "non_concluant"
                         and previous_result.get("value") == current)
        if new_reference:
            start = max(start,previous_result["comparison_ended_at"])
        reference_cycles = circuit_c.compared_cycles(self.circuit_cycles,start,now,water["outside"])
        if now-start<45*60 or (len(reference_cycles)<circuit_c.MIN_CYCLES and now-start<circuit_c.MAX_TRIAL_SECONDS):
            status["reason"] = "attente_reference_confort_eau_et_cycles"
            return
        earlier = next((sample[3] for sample in reversed(history) if start <= sample[0] <= now-15*60),{})
        water_samples = {stamp:(target,supply) for when,_,outside,_,stamp,target,supply in history
                         if when>=start and stamp>=start and abs(outside-water["outside"])<=.5}.values()
        if len(water_samples)<3:
            status["reason"] = "reference_eau_non_comparable"
            return
        if not validated and attributed_trial and comfortable and all(
            room in earlier and earlier[room]["vote"] and earlier[room]["reported"] < v["reported"]
            and -.5 <= earlier[room]["gap"] <= .30 for room,v in rooms.items()
        ):
            status["comfort"] = "observe_dans_le_contexte_actuel"
        votes = [room for room,v in rooms.items() if v["vote"] and v["action"]=="heating"
                 and room in earlier and earlier[room]["vote"] and earlier[room]["action"]=="heating"
                 and v["reported"]>earlier[room]["reported"]
                 and v["gap"]>=.45 and .45<=earlier[room]["gap"]<=v["gap"]+.10
                 and v["gap"]-earlier[room]["gap"]<.35]
        goal = None
        if current != fallback and any(gap > .30 for gap in gaps.values()):
            status["reason"] = "palier_a_reevaluer_deficit_ou_distribution"
        forecast = n(report["weather"].get("outside_30m"))
        recent=[sample[3] for sample in history if start<=sample[0] and 0<=now-sample[0]<=15*60]
        stable_lowering = circuit_c.stable_at_target(rooms,recent,now)
        if len(votes)>=3 and all(gap>=-.35 for gap in gaps.values()):
            if report["order"] is not None:
                status["reason"] = "correction_locale_prioritaire_eau_disponible"
                return
            failed_local = sum(report["room_decisions"].get(room)=="essai_precedent_defavorable" for room in votes)
            if water["supply"] >= 43 and failed_local < 3:
                status["reason"] = "depart_chaud_verifier_delivrance_locale"
                return
            if (not validated and attributed_trial and current > fallback
                and all(abs(target-supply)<=circuit_c.FOLLOW_ERROR for target,supply in water_samples)):
                # The prior physical step sizes only bound one further probe. Its
                # comfort and energy findings do not carry into this context.
                upper = min(current+.5,circuit_c.upper_bound(config,water,current,attributed_trial))
                status["upper"] = upper
            if current+.5<=upper:
                goal = current+.5
        elif (not missing and current-.5>=config.minimum
              and (not new_reference or (len(reference_cycles)>=circuit_c.MIN_CYCLES
                                         and circuit_c.metrics(reference_cycles)["fioul_estime_l_h"] is not None))
              and (validated is None or validated.get("energy") not in ("provisoire","defavorable"))
              and not (current != fallback and validated is None
                       and (saved.get("validated") or {}).get("energy") == "provisoire"
                       and circuit_c.comparable(saved["validated"].get("context"),context))
              and circuit_c.independent_room_reports(rooms,recent,now)
              and (all(
            gap<=-.2 and room in earlier and earlier[room]["reported"] < rooms[room]["reported"]
            and earlier[room]["gap"]-gap>=-.20 for room,gap in gaps.items()
        ) or (stable_lowering and (current == fallback or validated is not None)))
              and ((forecast is not None and forecast>=water["outside"]-.5)
               or water["regime"]=="night" and abs(water["outside"]-history[0][2])<=.5)):
            goal = current-.5
        if goal is None or goal<current and report["order"] is not None:
            if status["reason"] == "ok":
                status["reason"] = "pas_de_palier_justifie_ou_correction_locale_prioritaire"
            return
        if any(failure["value"]==goal and circuit_c.comparable(failure["context"],context)
               for failure in saved.get("failures", [])):
            status["reason"] = "palier_refuse_dans_un_contexte_comparable"
            return
        low_margin = goal<current and any(gap>-.2 for gap in gaps.values())
        status["reason"] = ("confort_stable_a_la_cible" if low_margin else
                            "marge_confort" if goal<current else "deficit_collectif_confirme")
        report.update(duty="Circuit C",reason=status["reason"],
                      order={"adaptive_c":True,"zone":eid,"eid":eid,"before":current,"want":goal,
                             "regime":regime,"owner":water["owner"],"topic":water["topic"],
                             "gate":water["bridge"]["gate"],"context":context,
                             "fallback":fallback,"goals":goals,"gaps":gaps,"votes":votes,"goal":None,
                             "stable_at_target":low_margin,
                             "reference_start":start,"water_before":median(target for target,_ in water_samples),
                             "supply_before":median(supply for _,supply in water_samples),
                             "outside_before":water["outside"],
                             "sun_before":water["sun"],"wilo_before":list(water["pump_settings"]),
                             "policy_before":list(water["signature"]),
                             "end":min(water["end"]-self.return_lead,now+circuit_c.MAX_TRIAL_SECONDS)})

    def dispatch_circuit(self, order, phase, now, owner, topic, *, reason):
        command = uuid4().hex
        before, target = order["before"],order["want"]
        if phase=="returning":
            before, target = target,before
        expires = now+min(90,order["end"]-now) if phase=="pending" else now+90
        payload = {"id":command,"regime":order["regime"],"before":round(before*10),
                   "target":round(target*10),"owner":owner,"expires":expires,"gate":order["gate"]}
        self.mark(now,reason,phase=phase,order=order,sent_at=now,circuit_command=command,
                  receipt=None,owned=None,trial_outcome=None,
                  circuit_failure=self.data.get("circuit_failure") if phase=="returning" else None,
                  **boost_observer.on_dispatch(self.data,order,now))
        self.live_dispatch = now
        self.backend.write_circuit(topic,payload)

    def advance_circuit(self, rows, now, reread):
        phase, order = self.data["phase"], self.data["order"]
        regime, eid = order["regime"],order["eid"]
        sent = self.data["sent_at"]
        command = self.data["circuit_command"]
        proof_at, proof = modbus_proof(rows,now)
        config = self.adaptive_c
        water = circuit_observation(rows,self.last,config,now)[0] if config else None
        rooms, _ = self.rooms_for_circuit(rows,now,self.last["salon_probe"])
        actual = n((proof or {}).get("zone_c_"+regime))
        owner = ((proof or {}).get("zone_c_owners") or {}).get(regime)
        target = order["before"] if phase=="returning" else order["want"]
        bridge, _ = circuit_channel(proof or {})
        if proof and bridge.get("gate") != order.get("gate"):
            self.mark(now,"coupure_pont_rearmement_circuit_requis",phase="attention")
            return
        if phase in ("pending","returning"):
            if proof_at is not None and proof_at>=int(sent) and owner==command and actual==target and setpoint(rows.get(eid,{}),eid)==target:
                if phase=="returning":
                    self.finish_circuit(order,now,target,command,None,"repli_circuit_confirme")
                else:
                    self.mark(now,"palier_circuit_confirme_modbus",phase="active")
                    if (self.live_dispatch==sent and now-sent<=self.confirm_timeout and water
                        and not self.wilo_recovery_pending and self.flow_ready is not None
                        and water["regime"]==regime
                        and abs(water["outside"]-order["outside_before"])<=2 and water["sun"]==order["sun_before"]
                        and list(water["pump_settings"])==order["wilo_before"]
                        and circuit_c.comparable(order.get("context"),
                                                 circuit_c.context(water,{eid:room["target"] for eid,room in rooms.items()},config))):
                        baseline = circuit_c.compared_cycles(self.circuit_cycles,order["reference_start"],sent,
                                                             order["outside_before"])
                        # The pre-command water target must survive confirmation latency.
                        self.circuit_trial = circuit_c.Trial(now,order,
                            {**water,"target":order["water_before"],"supply":order["supply_before"]},rooms,baseline,
                            command_at=sent)
            elif now-sent>self.confirm_timeout:
                self.mark(now,"commande_circuit_non_confirmee_modbus",phase="attention")
            return
        if proof is not None and (owner!=command or actual!=target):
            self.mark(now,"consigne_externe_ou_preuve_circuit_perdue",phase="attention")
            return
        reason = "essai_circuit_interrompu" if (self.circuit_trial is None or water is None
                  or self.wilo_recovery_pending or self.flow_ready is None
                  or self.wilo_advanced_at is None or not 0<=now-self.wilo_advanced_at<=240) else None
        at_deadline = now>=order["end"]-self.return_lead
        result = None
        if reason is None:
            reason, result = self.circuit_trial.observe(now,water,rooms,self.circuit_cycles,self.decision.max_gap,
                                                        at_deadline=at_deadline)
            if reason is None and at_deadline:
                reason = "echeance_essai_circuit_sans_validation"
        if reason is None:
            return
        if result is not None:
            self.finish_circuit(order,now,target,command,result,"palier_circuit_conserve")
            return
        self.circuit_trial = None
        if reason in ("confort_degrade","energie_defavorable"):
            self.store(circuit_failure=reason)
        if not self.legacy_clear() or not self.backend.clear():
            self.blocked("autre_regulateur_ou_journal_actif")
            return
        latest = reread()
        now = self.clock() if self.clock else now
        _, proof = modbus_proof(latest,now)
        if not proof or proof.get("hot_water_pump")!="off" or proof.get("zone_c_pump")!="on":
            self.blocked("repli_circuit_attend_lecture_et_fin_ecs")
            return
        if (proof.get("zone_c_native_regime") != regime
            or circuit_channel(proof)[0].get("gate") != order.get("gate")
            or (proof.get("zone_c_owners") or {}).get(regime)!=command
            or n(proof.get("zone_c_"+regime))!=target or setpoint(latest.get(eid,{}),eid)!=target):
            self.mark(now,"programme_ou_propriete_circuit_modifie",phase="attention")
            return
        self.dispatch_circuit(order,"returning",now,command,proof.get("zone_c_command_topic"),reason=reason)

    def finish_circuit(self,order,now,value,owner,result,reason):
        records = dict(self.data.get("circuit_c",{}))
        regime = order["regime"]
        previous = records.get(regime,{})
        failures = list(previous.get("failures",[]))
        failure = self.data.get("circuit_failure")
        if failure and order.get("context"):
            failures = [item for item in failures if not
                        (item["value"]==order["want"] and circuit_c.comparable(item["context"],order["context"]))]
            failures.append({"value":order["want"],"context":order["context"],"reason":failure,"at":now})
        records[regime] = {"value":value,"owner":owner,"gate":order["gate"],"fallback":order["fallback"],
                           "validated":result or previous.get("validated"),
                           "failures":failures,
                           "retry_after":now if result else now+RETRY_AFTER_POOR_S,
                           "retry_context":order.get("context") if failure else None}
        self.circuit_trial = None
        self.mark(now,reason,phase="idle",order=None,circuit_command=None,circuit_c=records,
                  last_completed=now,circuit_failure=None,last_evaluation={"result":reason,"at":now})

    def dispatch(self, order, phase, now, prior, *, trial_outcome=None):
        target=order["want"] if phase=="pending" else order["before"]
        reason="intention_commande" if phase=="pending" else "intention_retour"
        self.post_return_trial=None
        self.mark(now,reason,phase=phase,order=order,sent_at=now,receipt=None,trial_outcome=trial_outcome,
                  confirmed_update=None,eve_confirmed_updates=None,confirmation_blocker=None,danfoss_dispatch=None,
                  **(boost_observer.on_dispatch(self.data,order,now) if phase=="pending" else {}))
        self.live_dispatch=now
        receipt=self.backend.write(order["eid"],target,order["before"])
        dispatch_status = getattr(self.backend, "danfoss_dispatch", None) if order["eid"] in DANFOSS else None
        if receipt and all(receipt[e]!=prior[e] for e in receipt):
            self.store(receipt=receipt,danfoss_dispatch=dispatch_status)
            if order["eid"] in DANFOSS:
                rows=self.backend.read_confirmation(order["eid"])
                self.check_confirmation(rows,self.clock() if self.clock else now)
        else:
            if dispatch_status is not None:
                self.store(danfoss_dispatch=dispatch_status)
            self.blocked("service_ha_sans_contexte_attribuable")

    def blocked(self,reason):
        self.last["dispatch_blocker"]=reason

    def check_confirmation(self, rows, now):
        phase=self.data["phase"]
        order=self.data["order"]
        target=order["want"] if phase=="pending" else order["before"]
        receipt=self.data.get("receipt")
        sent_at=self.data["sent_at"]
        blocker=confirmation_blocker(rows,order,receipt,target,sent_at,now)
        if blocker:
            self.blocked(blocker)
            if now-sent_at>self.confirm_timeout:
                self.mark(now,"commande_ou_retour_non_attribuable_verifier_manuellement",phase="attention",
                          confirmation_blocker=blocker)
            return
        if phase=="returning":
            self.complete(order,now,"retour_confirme_dans_ha",rows)
            return
        self.mark(now,"commande_confirmee_dans_ha",phase="active",owned=receipt,
                  confirmed_update=state_version(rows[order["eid"]])[2] if order["eid"] in DANFOSS else None,
                  eve_confirmed_updates={e:state_version(rows[e])[2] for e in receipt} if order["eid"]==LEAD else None,
                  **(boost_observer.on_confirmation(order,receipt,sent_at,now) if self.live_dispatch==sent_at else {}))
        if (self.live_dispatch==sent_at and now-sent_at<=self.confirm_timeout
            and self.last.get("circuit") and order.get("baseline")):
            self.trial=Trial(order,self.last,rows,now)

    def quarantine_danfoss(self, now, reason, rows):
        command = {key:self.data.get(key) for key in ("order","owned","receipt","sent_at","confirmed_update")}
        if not valid_danfoss_incident_command(command):
            return
        eid = command["order"]["eid"]
        command["confirmed_at"] = confirmed_danfoss_session(self.data,now)
        incidents = dict(self.data.get("danfoss_incidents",{}))
        incidents[eid]={"reason":reason,"opened_at":now,"command":command}
        incidents[eid].update({
            "dispatch": self.data.get("danfoss_dispatch"),
            "initial_setpoint": command["order"]["before"],
            "requested_setpoint": command["order"]["want"],
            "observed_setpoint": setpoint(fresh(rows,eid,now,ROOM_REPORT_AGE),eid),
        })
        if self.last.get("danfoss_history_blocker"):
            incidents[eid]["recorder_reason"]=self.last["danfoss_history_blocker"]
        if self.data.get("confirmation_blocker"):
            incidents[eid]["confirmation_blocker"]=self.data["confirmation_blocker"]
        self.trial = None
        self.post_return_trial = None
        self.isolation_reports.pop(eid,None)
        self.mark(now,"quarantaine_danfoss",danfoss_incidents=incidents,phase="idle",
                  order=None,owned=None,receipt=None,confirmed_update=None,trial_outcome=None,
                  confirmation_blocker=None,last_evaluation={"result":"effet_non_mesurable","at":now})

    def observe_incidents(self, rows, now, reread):
        unresolved = self.unresolved_incidents()
        if not unresolved:
            return
        incidents = dict(self.data["danfoss_incidents"])
        cooldown = dict(self.data.get("cooldown",{}))
        events = list(self.data.get("events",[]))
        latest = None
        for eid, incident in unresolved.items():
            command = incident["command"]
            order = command["order"]
            sent_at = command["sent_at"]
            reason = danfoss_incident_resolution(rows,order,sent_at,now)
            updated = state_version(rows.get(eid,{}))[2]
            # A pre-command snapshot cannot close a write that timed out.
            if (reason and updated is not None and sent_at<=updated<=now
                and (command.get("confirmed_at") is not None or now>=order["end"])):
                if latest is None:
                    latest = reread()
                read_at = self.clock() if self.clock else now
                if (self.danfoss_snapshot_matches(rows,latest,eid)
                    and danfoss_incident_resolution(latest,order,sent_at,read_at)==reason):
                    incidents[eid]={**incident,"resolved_at":read_at,"resolution":reason}
                    cooldown[eid]=read_at
                    events.append({"at":read_at,"event":reason,"zone":eid})
                    self.isolation_reports.pop(eid,None)
                    continue
            report = isolated_manual_report(rows,eid,order["before"],sent_at,now)
            if report is None:
                self.isolation_reports.pop(eid,None)
                continue
            signature, reported = report
            previous, first, last = self.isolation_reports.get(eid,(signature,reported,reported))
            if previous!=signature or not 0<=reported-last<=MAX_REPORT:
                first=reported
            self.isolation_reports[eid]=(signature,first,reported)
        if incidents!=self.data["danfoss_incidents"]:
            self.store(danfoss_incidents=incidents,cooldown=cooldown,events=events[-40:])

    def independent_local_allowed(self, rows, eid, now, required=()):
        incidents = self.unresolved_incidents()
        if any(affected not in incidents for affected in required):
            return False
        if not incidents:
            return True
        if eid not in DANFOSS or eid in incidents:
            return False
        hydraulic = wilo_data(rows,now)
        circuit, _ = plumbing(rows,now)
        if (not circuit or not hydraulic["valid"] or hydraulic["flow"]<=.15
            or self.wilo_advanced_at is None or not 0<=now-self.wilo_advanced_at<=240):
            return False
        for affected,incident in incidents.items():
            command = incident["command"]
            report = isolated_manual_report(rows,affected,command["order"]["before"],command["sent_at"],now)
            evidence = self.isolation_reports.get(affected)
            if (report is None or evidence is None or report[0]!=evidence[0]
                or not 0<=report[1]-evidence[2]<=MAX_REPORT or evidence[2]-evidence[1]<LOCAL_SEPARATION_SECONDS):
                return False
        return True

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
        schedule = a(row).get("schedule")
        plan = danfoss_schedule(rows,eid,now)
        if plan is None:
            self.blocked("programme_danfoss_non_confirme")
            return
        slot, _ = plan
        original_slot = order.get("slot_end") or window(schedule,data["sent_at"])
        if original_slot is None:
            self.blocked("creneau_danfoss_initial_non_confirme")
            return
        same_slot = now < original_slot and slot == original_slot and n(a(row).get("at_home_setpoint")) == order["before"]
        reason = scheduled_danfoss_return(rows,order,data["sent_at"],now)
        if reason:
            latest = reread()
            read_at = self.clock() if self.clock else now
            if (self.danfoss_snapshot_matches(rows,latest,eid)
                and scheduled_danfoss_return(latest,order,data["sent_at"],read_at)==reason):
                self.complete(order,read_at,reason,latest)
            else:
                self.blocked("programme_ou_propriete_modifie_aucun_ecrasement")
            return
        if not allow_write:
            return
        if not same_slot:
            self.blocked("attente_consigne_du_nouveau_creneau")
            return
        sleeping = state(rows,HOUSE_STATE)=="asleep"
        policy = (DANFOSS[eid],HOUSE_MODE) if sleeping else (DANFOSS[eid],HOUSE_MODE,HOUSE_STATE)
        if any(state_version(rows[e])[2] is None or state_version(rows[e])[2]>data["sent_at"]
               for e in policy):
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
        independent = self.independent_local_allowed(rows,eid,now,order.get("isolated_from",()))
        due = (now+self.return_lead>=order["end"] or not self.last.get("circuit") or not independent
               or (reported is not None and reported>confirmed_at and temp is not None
                   and 10<=temp<=31 and temp>=order["goal"]-.05))
        if not independent:
            self.trial = None
        outcome = self.evaluate_trial(rows,now)
        if not due:
            return
        if not self.legacy_clear() or not self.backend.clear():
            self.blocked("autre_regulateur_ou_journal_actif")
            return
        if sleeping or not owned:
            history = self.backend.danfoss_history(eid,data["sent_at"]-1,now)
            blocker = danfoss_history_blocker(
                history,rows,order,data["sent_at"],confirmed_at,data.get("confirmed_update"),now,
                sleep_transition=sleeping,directly_owned=owned)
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
            or (sleeping and stamp(latest.get(HOUSE_STATE,{}).get("last_changed")) !=
                stamp(rows[HOUSE_STATE].get("last_changed")))
            or not self.danfoss_snapshot_matches(rows,latest,eid)):
            self.blocked("programme_ou_propriete_modifie_aucun_ecrasement")
            return
        if not self.independent_local_allowed(latest,eid,now,order.get("isolated_from",())):
            self.trial = None
            outcome = None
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
            or (order.get("slot_end") is not None and now>=order["slot_end"])
            or not self.independent_local_allowed(rows,order["eid"],now,order.get("isolated_from",()))):
            self.post_return_trial = None
            return
        outcome, continuous = trial.evaluate(rows,self.last,now,self.decision.max_gap)
        if outcome:
            self.mark(now,"effet_danfoss_observe_apres_restitution",
                      last_evaluation={**outcome,"apres_restitution":True})
        if outcome or not continuous:
            self.post_return_trial = None

    def eve_return(self, rows, now, reread, *, observe_only=False):
        order = self.data["order"]
        owned = self.data["owned"]
        sent_at = n(self.data["sent_at"])
        def checked_status(sample, checked_at):
            status = eve_return_status(sample,order,owned,sent_at,checked_at)
            if observe_only or status == EVE_ALREADY_RESTORED:
                return status, False
            # One fresh head is enough to observe a conflict, even if its
            # peer is missing. Latch it before any Recorder read or early exit.
            for eid in (LEAD,FOLLOWER):
                row = fresh(sample,eid,checked_at,ROOM_REPORT_AGE)
                updated = state_version(row)[2]
                if (row and updated is not None and sent_at<=updated<=checked_at+5
                    and ctx(row)!=owned[eid] and not unlinked_report(row)):
                    reason = status if status not in (None,EVE_REPORTS_MISSING) else EVE_OWNERSHIP_LOST
                    self.blocked(reason)
                    self.mark(checked_at,reason,phase="attention")
                    self.trial = None
                    return reason, True
            return status, False

        status, conflict = checked_status(rows,now)
        if conflict:
            return
        if status == EVE_ALREADY_RESTORED:
            latest = reread()
            read_at = self.clock() if self.clock else now
            if eve_return_status(latest,order,owned,sent_at,read_at) == EVE_ALREADY_RESTORED:
                self.complete(order,read_at,EVE_ALREADY_RESTORED,latest)
            else:
                self.blocked("retour_eve_deja_retabli_non_confirme")
            return
        if observe_only:
            return
        if status not in (None,EVE_OWNERSHIP_LOST):
            self.blocked(status)
            if status != EVE_REPORTS_MISSING or now>=order["end"]:
                self.mark(now,status,phase="attention")
            self.trial = None
            return

        temp = n(a(fresh(rows,EVE,now,ROOM_REPORT_AGE)).get("current_temperature"))
        outcome = self.evaluate_trial(rows,now)
        due = (now+self.return_lead>=order["end"] or not self.last.get("circuit")
               or (order["goal"] is not None and temp is not None and temp>=order["goal"]-.05))
        if not due:
            return
        if not self.legacy_clear() or not self.backend.clear():
            self.blocked("autre_regulateur_ou_journal_actif")
            return
        latest = reread()
        now = self.clock() if self.clock else now
        status, conflict = checked_status(latest,now)
        if conflict:
            return
        if status == EVE_OWNERSHIP_LOST:
            anchors = self.data.get("eve_confirmed_updates")
            history_reader = getattr(self.backend,"eve_history",None)
            history = (history_reader(sent_at-1,now) if anchors and history_reader else {})
            if eve_telemetry_continuous(history,latest,order,owned,anchors,sent_at,now):
                # The Recorder read is not atomic with the write. Re-read all
                # policy inputs and reject a newer head version before sending.
                final = reread()
                now = self.clock() if self.clock else now
                status, conflict = checked_status(final,now)
                if conflict:
                    return
                if (status==EVE_OWNERSHIP_LOST and
                    all(state_version(final[e])==state_version(latest[e]) and
                        ctx(final[e])==ctx(latest[e]) for e in (LEAD,FOLLOWER))):
                    status = None
                latest = final
        if status == EVE_ALREADY_RESTORED:
            self.complete(order,now,EVE_ALREADY_RESTORED,latest)
        elif status is not None:
            self.blocked(status)
            if (status!=EVE_OWNERSHIP_LOST or now>=order["end"] or not all(
                ctx(latest.get(e,{}))==owned[e] or unlinked_report(latest.get(e,{}))
                for e in (LEAD,FOLLOWER))):
                self.mark(now,status,phase="attention")
        else:
            prior = {e:ctx(latest[e]) for e in (LEAD,FOLLOWER)}
            self.dispatch(order,"returning",now,prior,trial_outcome=outcome)

    def record_circuit_comparison(self, rows, now):
        saved = self.data.get("circuit_c",{}).get("day",{})
        validated = saved.get("validated") or {}
        if validated.get("energy")!="provisoire" or not self.adaptive_c or self.stop_c:
            return
        observed = validated["observation_at"]
        if self.data["phase"]!="idle":
            self.end_circuit_comparison(saved,validated,now,"autre_session_de_regulation")
            return
        if validated.get("comparison_complete"):
            # Journals from the previous candidate could close a still-provisional result.
            self.end_circuit_comparison(saved,validated,now,"ancienne_comparaison_close")
            return
        water, _ = circuit_observation(rows,self.last,self.adaptive_c,now)
        rooms, missing = self.rooms_for_circuit(rows,now,self.last["salon_probe"])
        if (water is None or self.wilo_recovery_pending or missing or water["owner"] != saved["owner"]
            or water["bridge"]["gate"] != saved["gate"] or water["current"] != validated["value"]
            or not circuit_c.comparable(validated["context"],
                                        circuit_c.context(water,{eid:r["target"] for eid,r in rooms.items()},
                                                          self.adaptive_c))
            or any(room["gap"] > .30 for room in rooms.values()) and validated["water_step"] < 0):
            self.end_circuit_comparison(saved,validated,now,"conditions_de_comparaison_modifiees")
            return
        deadline = observed + circuit_c.ENERGY_WINDOW_SECONDS
        comparison_end = min(deadline,now)
        # One changed target can span several full burner cycles. Even the cycles
        # between the setting change and its restoration may be confounded.
        if any(cycle.get("room_target_changes") and observed < cycle["next_start"] <= comparison_end
               for cycle in self.circuit_cycles):
            self.end_circuit_comparison(saved,validated,now,"consignes_locales_modifiees")
            return
        cycles = circuit_c.compared_cycles(self.circuit_cycles,observed,comparison_end,validated["context"]["outside"])
        after = circuit_c.metrics(cycles)
        verdict = circuit_c.energy_verdict(validated["cycles_avant"],after)
        if verdict == "provisoire":
            if now >= deadline:
                self.end_circuit_comparison(saved,validated,now,"couverture_energie_insuffisante",after)
            return
        result = {**validated,"cycles_apres":after,"energy":verdict,"comparison_complete":True,
                  "comparison_ended_at":now}
        if verdict == "defavorable" and validated["water_step"] < 0:
            # A confirmed downward trial is exactly one half-degree, including old journals.
            result.setdefault("previous_value",validated["value"]+.5)
            result["delayed_reversal"] = True
            context = validated["context"]
            failures = [item for item in saved.get("failures",[]) if not
                        (item["value"]==validated["value"] and circuit_c.comparable(item["context"],context))]
            failures.append({"value":validated["value"],"context":context,"reason":"energie_defavorable_differee","at":now})
            saved = {**saved,"failures":failures}
        self.store(circuit_c={**self.data["circuit_c"],"day":{**saved,"validated":result}})

    def end_circuit_comparison(self, saved, validated, now, reason, after=None):
        result = {**validated,"energy":"non_concluant","comparison_complete":True,"comparison_ended_at":now,
                  "comparison_reason":reason,
                  "comparison_interrupted":reason!="couverture_energie_insuffisante" or validated.get("comparison_interrupted",False)}
        if after is not None:
            result["cycles_apres"] = after
        self.store(circuit_c={**self.data["circuit_c"],"day":{**saved,"validated":result}})

    def circuit_operator(self, rows, now):
        proof_at, proof = modbus_proof(rows,now)
        status = self.last.setdefault("adaptive_circuit",{}) if self.stop_c or self.rearm_c else None
        bridge, topic = circuit_channel(proof or {})
        request = self.data.get("circuit_request") or {}
        order = self.data.get("order") or {}
        previous = self.data.get("circuit_c",{}).get("day",{})
        active_c = order.get("eid") in CIRCUIT_SETTINGS and self.data["phase"]!="idle"
        if self.stop_c:
            self.circuit_trial = None
            self.circuit_history.clear()
            if not bridge:
                status["reason"] = "arret_c_attend_confirmation_du_pont"
            elif bridge.get("state")=="stopped":
                result = bridge.get("restoration")
                recorded = self.data.get("circuit_operator") or {}
                known_gate = order.get("gate") if active_c else previous.get("gate")
                if (active_c or previous.get("owner")) and result=="no_owned_write" and known_gate != request.get("gate"):
                    result = "unverified"
                if active_c and not order.get("adaptive_c"):
                    result = "unverified"
                reason = {"confirmed":"arret_c_repli_relu_confirme",
                          "no_owned_write":"arret_c_sans_ecriture_attribuee"}.get(result,"arret_c_restitution_non_verifiee")
                status.update(reason=reason,restored_value=n(bridge.get("value"))/10 if n(bridge.get("value")) is not None else None,
                              rearm_gate=bridge["gate"])
                if recorded.get("gate")!=bridge["gate"] and self.data.get("reason")!="journal_illisible_preserve":
                    update = {"circuit_operator":{"gate":bridge["gate"],"reason":reason}}
                    if active_c:
                        update.update(phase="attention" if result=="unverified" else "idle",
                                      order=order if result=="unverified" else None)
                    if active_c or self.data["phase"]=="idle":
                        self.mark(now,reason,**update)
                    else:
                        self.store(**update)
            elif bridge.get("state")=="ready":
                status["reason"] = "arret_c_attend_confirmation_du_pont"
                self.request_circuit_control("stop",bridge,topic,request,now)
            else:
                status["reason"] = "arret_c_en_cours_au_pont"
            # Other local sessions can still follow their original restoration.
            return active_c

        if (active_c and order.get("adaptive_c") and self.data["phase"]=="attention"
            and bridge.get("state")=="ready" and bridge["gate"]==order.get("gate")):
            # Stop the same bridge session first: an unconfirmed step may still
            # be queued, or the bridge may still own the preceding setting.
            status = self.last.setdefault("adaptive_circuit",{})
            status.update(reason="ordre_c_incertain_arret_confirme_requis")
            status.pop("rearm_gate",None)
            return True

        if not self.rearm_c or not bridge or not self.adaptive_c:
            return False
        if not isinstance(self.rearm_c,str) or not valid_circuit_gate(bridge.get("gate")):
            return False
        gate, separator, value = self.rearm_c.partition(":")
        expected = n(value)
        if not separator or not circuit_c.setting(expected):
            return False
        actual = n(proof.get("zone_c_day"))
        if (request.get("operation")=="rearm" and request.get("gate")==gate
            and bridge.get("state")=="ready" and bridge.get("id")==request.get("id")
            and bridge.get("value")==expected*10 and actual==expected
            and not (self.data.get("circuit_operator") or {}).get("rearmed_gate")==bridge["gate"]):
            fallback = self.adaptive_c.fallback("day")
            record = {**previous,"value":actual,"owner":None,"fallback":fallback,"gate":bridge["gate"],
                      "retry_after":now+300,"retry_context":None,"rearmed_at":now}
            failure = self.data.get("circuit_failure")
            if failure and order.get("context"):
                record["failures"] = (previous.get("failures",[])+[
                    {"value":order["want"],"context":order["context"],"reason":failure,"at":now}])
            updates = {"circuit_c":{**self.data.get("circuit_c",{}),"day":record},
                       "circuit_operator":{"rearmed_gate":bridge["gate"]},"circuit_failure":None}
            if active_c:
                updates.update(phase="idle",order=None,circuit_command=None)
            self.circuit_history.clear()
            if active_c or self.data["phase"]=="idle":
                self.mark(now,"rearmement_circuit_confirme_sans_attribution",**updates)
            else:
                self.store(**updates)
            status["reason"] = "rearmement_circuit_confirme_sans_attribution"
            return active_c

        if gate != bridge["gate"]:
            return False
        status.update(reason="rearmement_circuit_attend_lectures_concordantes",rearm_gate=bridge["gate"])
        if (self.last.get("order") or {}).get("eid") in CIRCUIT_SETTINGS:
            self.last.update(order=None,duty="aucune",reason=status["reason"])
        water, _ = circuit_observation(rows,self.last,self.adaptive_c,now)
        if (water is None or actual!=expected or water["owner"] is not None
            or not self.adaptive_c.minimum<=expected<=self.adaptive_c.maximum
            or not self.legacy_clear() or not self.backend.clear()):
            self.circuit_rearm_sample = None
            return active_c
        prior = self.circuit_rearm_sample
        self.circuit_rearm_sample = (gate,expected,proof_at)
        if (prior and prior[:2]==(gate,expected) and 0 < proof_at-prior[2] <= 150
            and self.data.get("reason")!="journal_illisible_preserve"):
            self.request_circuit_control("rearm",bridge,topic,request,now,before=round(expected*10))
        return active_c

    def request_circuit_control(self, operation, bridge, topic, previous, now, **fields):
        if (previous.get("operation")==operation and previous.get("gate")==bridge["gate"]
            and now < previous.get("expires",0)):
            return
        request = {"operation":operation,"id":uuid4().hex,"gate":bridge["gate"],"expires":now+90,**fields}
        if self.data.get("reason")!="journal_illisible_preserve":
            self.store(circuit_request=request)
        self.backend.write_circuit(topic,request)

    def remember_eve(self, rows):
        if (not self.data.get("circuit_eve_expected") and self.data.get("reason")!="journal_illisible_preserve"
            and circuit_eve_present(rows)):
            self.store(circuit_eve_expected=True)

    def step(self,rows,clean,now,reread=None,*,cycles=()):
        def reread_rooms():
            if reread is None:
                return rows
            latest = reread()
            self.remember_eve(latest)
            self.recheck_boost_observations(latest, clean, self.clock() if self.clock else now)
            return latest

        self.circuit_cycles = cycles
        try:
            self.error=None
            self.remember_eve(rows)
            self.observe_wilo_recovery(rows,now)
            self.last=self.plan(rows,clean,now)
            self.record_boost_policies(rows,now)
            self.observe_boosts(rows,now)
            diverged = self.decision.probe.get("diverged",False)
            if diverged != self.data.get("salon_probe_diverged",False) and self.data.get("reason")!="journal_illisible_preserve":
                self.store(salon_probe_diverged=diverged)
            operator_busy = self.circuit_operator(rows,now)
            if not self.enabled or operator_busy:
                return self.reply()
            self.record_circuit_comparison(rows,now)
            proof,_=modbus_proof(rows,now)
            if proof is None:self.proof=None;self.resumed=False
            elif self.proof is None:self.proof=proof
            elif proof>self.proof:self.resumed=True;self.proof=proof
            elif proof<self.proof:self.resumed=False;self.proof=proof
            self._step(rows,clean,now,reread_rooms)
        except Exception as e:
            self.error=type(e).__name__
        return self.reply()

    def _step(self,rows,clean,now,reread):
        self.observe_incidents(rows,now,reread)
        phase=self.data["phase"];p=self.data.get("order")
        if p and p.get("adaptive_c") and phase in ("pending","returning","active"):
            self.advance_circuit(rows,now,reread)
            return
        if phase=="attention":
            if (isinstance(p,dict) and p.get("eid")==LEAD
                and validated_record({**self.data,"phase":"active"})):
                self.eve_return(rows,now,reread,observe_only=True)
                return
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
            if self.data["phase"]=="attention" and valid_danfoss_incident_command(self.data):
                self.quarantine_danfoss(now,self.last.get("dispatch_blocker") or self.data["reason"],rows)
            return
        if phase in ("pending","returning"):
            self.check_confirmation(rows,now)
            return
        if phase=="active":
            if p["eid"] in DANFOSS:
                self.danfoss_return(rows,now,reread)
                if self.data["phase"]=="active" and now>=p["end"] and self.last.get("dispatch_blocker"):
                    self.quarantine_danfoss(now,self.last["dispatch_blocker"],rows)
                return
            if p["eid"]==LEAD:
                self.eve_return(rows,now,reread)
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
            outcome=self.evaluate_trial(rows,now)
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
        if not self.independent_local_allowed(rows,p["eid"],now):
            self.blocked("independance_essai_local_non_confirmee")
            return
        if not self.resumed:
            self.blocked("attente_nouvelle_lecture_diematic")
            return
        if not self.legacy_clear() or not self.backend.clear():
            self.blocked("autre_regulateur_ou_journal_actif")
            return
        if p["eid"] in CIRCUIT_SETTINGS and (self.wilo_advanced_at is None or not 0<=now-self.wilo_advanced_at<=240):
            self.blocked("attente_compteur_vie_wilo")
            return
        if p["end"]<now+max(300,self.return_lead+60) or now-self.data.get("last_completed",0)<300:
            self.blocked("delai_entre_commandes_ou_fin_du_programme")
            return
        fresh_rows=reread()
        now=self.clock() if self.clock else now
        if not self.independent_local_allowed(fresh_rows,p["eid"],now):
            self.blocked("independance_essai_local_non_confirmee")
            return
        if p["eid"] in CIRCUIT_SETTINGS:
            self.observe_wilo_recovery(fresh_rows,now,qualify=False)
            if self.wilo_recovery_pending or self.flow_ready is None:
                self.circuit_history.clear()
        latest=self.plan(fresh_rows,clean,now,record=False)
        new=latest["order"]
        if p.get("adaptive_c"):
            latest_life = latest["hydraulic"]["life"]
            if (latest_life is None or self.wilo_life is None or latest_life<self.wilo_life
                or new is None or any(new.get(key)!=p.get(key) for key in
                                  ("eid","before","want","owner","topic","gate","goals","votes","stable_at_target"))):
                self.blocked("decision_circuit_modifiee_a_la_relecture")
                return
            if bool(p.get("energy_return")) != bool(new.get("energy_return")):
                self.blocked("decision_circuit_modifiee_a_la_relecture")
                return
            if new.get("energy_return"):
                original = {**new,"before":new["want"],"want":new["before"]}
                self.dispatch_circuit(original,"returning",now,new["owner"],new["topic"],
                                      reason="repli_energie_defavorable_differee")
                return
            self.dispatch_circuit(new,"pending",now,new["owner"],new["topic"],reason="intention_palier_circuit")
            return
        if (new is None or (new["zone"],new["before"],new["want"],new["refs"])
            != (p["zone"],p["before"],p["want"],p["refs"]) or not same_policy(fresh_rows,p,now)):
            self.blocked("decision_modifiee_a_la_relecture")
            return
        if "boost_policy" in p:
            planned, checked = p["boost_policy"], new.get("boost_policy") or {}
            if (planned["action"], planned["minutes"]) != (checked.get("action"), checked.get("minutes")):
                self.blocked("duree_du_boost_modifiee_a_la_relecture")
                return
            new["end"] = min(new["end"], p["end"])
        if not ownership(fresh_rows,p,"refs",p["before"]):
            self.blocked("consigne_ou_propriete_modifiee")
            return
        zones=latest["zones"]
        watched=zones if p["eid"]==DAY and p["want"]<p["before"] else (
            {e:z for e,z in zones.items() if z["gap"]>=.45} if p["eid"]==DAY else {p["zone"]:zones[p["zone"]]})
        baseline={e:{"temperature": (latest["salon_probe"]["temperature"]
                                     if e == SALON and (new.get("comfort_context") or {}).get("source")=="sonde_et_tete"
                                     else z["t"]), "goal":z["target"], "trend":z["slope_30m"]}
                  for e,z in watched.items()}
        order={**new,"baseline":baseline}
        if new["zone"] in (*DANFOSS, EVE):
            frame = self.boost_frame(fresh_rows,latest,new["zone"],now)
            seed = self.boost_observer.seed_for_order(self.data,new["zone"],frame,now)
            if seed is not None:
                order["boost_observation_seed"] = seed
        if new["eid"]==LEAD or new["eid"] in DANFOSS:
            order["slot_end"]=zones[new["zone"]]["end"]
        if new["eid"] in DANFOSS:
            if self.unresolved_incidents():
                order["isolated_from"]=sorted(self.unresolved_incidents())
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
