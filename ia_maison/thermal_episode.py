"""Conservative offline room episode classification (stdlib; no device I/O)."""
from __future__ import annotations

from math import isfinite
from statistics import median

MAX_GAP_S=180
ROOM_MAX_AGE_S=3600
CIRCUIT_MAX_AGE_S=180
LOCAL_MAX_AGE_S=180
WINDOW_S=1800
MIN_ROOM_WINDOW_S=600
WARM_SURFACE_MARGIN_C=4.0
COOL_SURFACE_MARGIN_C=1.0

def _num(v,lo=-float("inf"),hi=float("inf")):
    if isinstance(v,bool):
        return None
    try:v=float(v)
    except (ValueError,TypeError):return None
    return v if isfinite(v) and lo<=v<=hi else None

def _fresh(row,key,age_key,limit,lo,hi):
    return _num(row.get(key),lo,hi) if _num(row.get(age_key),0,limit) is not None else None

def _circuit(r):
    if _num(r.get("circuit_age_s"),0,CIRCUIT_MAX_AGE_S) is None:
        return "unknown",None
    dep=_num(r.get("supply_c"),0,95)
    ret=_num(r.get("return_c"),0,95)
    flow=_num(r.get("flow_m3h"),0,9.5)
    room=_fresh(r,"room_c","room_age_s",ROOM_MAX_AGE_S,5,35)
    pump=r.get("pump_on")
    if pump is False and flow is not None and flow>.10:
        return "contradictory",None
    if pump is False:
        return "pump_off",None
    if pump is not True or None in (dep,ret,flow,room):
        return "unknown",None
    delta=dep-ret
    if flow<=.10 or dep-room<2:
        return "not_demonstrated",None
    if delta<=.5:
        return "circulating_warm_low_delta",None
    return "available",round(1.163*flow*delta,3)

def _local(r):
    emitter=_fresh(r,"emitter_surface_c","emitter_age_s",LOCAL_MAX_AGE_S,0,100)
    ambient=_fresh(r,"emitter_ambient_c","emitter_age_s",LOCAL_MAX_AGE_S,5,40)
    if ambient is None:
        ambient=_fresh(r,"room_c","room_age_s",LOCAL_MAX_AGE_S,5,35)
    if None in (emitter,ambient):
        return None
    return emitter-ambient

def _trend(rows):
    points=[(t,_fresh(r,"room_c","room_age_s",ROOM_MAX_AGE_S,5,35)) for t,r in rows]
    if len(points)<5 or any(v is None for _,v in points) or points[-1][0]-points[0][0]<MIN_ROOM_WINDOW_S:
        return "unknown",None
    # Compare medians at both ends; a single spike never sets the result.
    n=max(2,len(points)//3)
    a=points[:n]; b=points[-n:]
    gap=median(t for t,_ in b)-median(t for t,_ in a)
    if gap<=0:
        return "unknown",None
    delta=median(v for _,v in b)-median(v for _,v in a)
    rate=delta*3600/gap
    if abs(delta)<.15 or abs(rate)<.15:
        trend="stable_or_below_resolution"
    else:
        trend="warming" if delta>0 else "cooling"
    return trend,round(rate,3)

def _confounders(r):
    return tuple(k for k in ("solar_gain","internal_gain","ac_active","window_open") if r.get(k) is True)

def _clear(r):
    return all(r.get(k) is False for k in ("solar_gain","internal_gain","ac_active","window_open"))

def _discontinuity(rows):
    if any(r.get("local_intervention") is True for _,r in rows):
        return "explicit_local_intervention"
    for i,(t,r) in enumerate(rows):
        value=_fresh(r,"room_c","room_age_s",ROOM_MAX_AGE_S,5,35)
        if value is None:
            continue
        for pt,pr in reversed(rows[:i]):
            if t-pt>300:
                break
            before=_fresh(pr,"room_c","room_age_s",ROOM_MAX_AGE_S,5,35)
            if before is not None and abs(value-before)>=.8:
                return "abrupt_room_sensor_change"
    return None

def _delivery_diagnostic(rows,comfort,local,transient):
    if transient or comfort not in ("below_and_flat","below_and_declining"):
        return "not_assessable_for_this_episode"
    now=rows[-1][0]
    recent=[(t,r) for t,r in rows if now-t<=12*60]
    if len(recent)<5 or now-recent[0][0]<10*60:
        return "not_assessable_for_this_episode"
    for _,r in recent:
        room=_fresh(r,"room_c","room_age_s",ROOM_MAX_AGE_S,5,35)
        target=_num(r.get("policy_target_c"),5,35)
        if (r.get("thermostat_action")!="heating" or room is None or target is None
                or round(target-room,3)<=.1):
            return "not_assessable_for_this_episode"
    circuit=[_circuit(r)[0] for _,r in recent]
    if all(c=="available" for c in circuit):
        if local=="near_ambient":
            return "local_delivery_shortfall_supported"
        return "check_local_delivery_or_room_losses"
    if all(c in ("pump_off","not_demonstrated") for c in circuit):
        return "circuit_delivery_not_demonstrated"
    return "unknown_hydraulic_evidence"

def classify(samples):
    """Classify a trailing contiguous episode. Optional evidence is UNKNOWN, not False.

    t is acquisition epoch seconds. Ages must reflect real source freshness, not
    retained MQTT receipt. Local emitter evidence assumes an identified emitter
    surface probe, not the shared pipe. Thermostat requests never imply valve
    opening. Circuit kW is shared, estimated and never treated as room delivery.
    """
    s=[]
    prev=None
    for r in samples:
        t=_num(r.get("t"),0)
        if t is None or (prev is not None and t<=prev):
            raise ValueError("sample timestamps must be valid and strictly increasing")
        if prev is not None and t-prev>MAX_GAP_S:
            s=[]
        s.append((t,r))
        prev=t
    if not s:
        raise ValueError("no samples")
    now,last=s[-1]
    s=[(t,r) for t,r in s if now-t<=WINDOW_S]
    circ,kw=_circuit(last)
    action=last.get("thermostat_action")
    demand={"heating":"requested","idle":"not_requested","off":"not_requested"}.get(action,"unknown")
    trend,rate=_trend(s)
    discontinuity=_discontinuity(s)
    current=_fresh(last,"room_c","room_age_s",ROOM_MAX_AGE_S,5,35)
    target=_num(last.get("policy_target_c"),5,35)
    gap=None if None in (target,current) else max(0,round(target-current,3))
    comfort=("unknown" if gap is None else "at_or_above_policy_target" if gap<=.1 else
        "below_but_improving" if trend=="warming" and not discontinuity else
        "below_and_declining" if trend=="cooling" and not discontinuity else
        "below_and_flat" if trend=="stable_or_below_resolution" and not discontinuity else
        "below_trend_uncertain")
    recent=s[-3:]
    margins=[_local(r) for _,r in recent]
    local_report_times={round(t-float(r["emitter_age_s"])) for t,r in recent if _num(r.get("emitter_age_s"),0,LOCAL_MAX_AGE_S) is not None}
    enough=len(local_report_times)==3 and len(recent)==3 and recent[-1][0]-recent[0][0]>=120
    local=(("warm" if all(m>=WARM_SURFACE_MARGIN_C for m in margins) else
            "near_ambient" if all(abs(m)<=COOL_SURFACE_MARGIN_C for m in margins) else "ambiguous")
           if enough and all(m is not None for m in margins) else "unknown")
    flags=tuple(sorted({flag for _,r in s for flag in _confounders(r)}))
    conditions="known_clear" if all(_clear(r) for _,r in s) else "confounded" if flags else "unknown"
    # Direct evidence of a warm emitter is not necessarily current hydraulic input:
    # residual heat, exterior solar heating and local gains stay distinguishable.
    phase,confidence="unclassified","low"
    training={"heat_gain":False,"passive_cooling":False,"residual":False}
    recent_warm=local=="warm"
    if recent_warm and circ=="available":
        phase,confidence="warm_local_emitter_with_circuit_supply","medium"
        training["heat_gain"]=conditions=="known_clear" and all(_circuit(r)[0]=="available" for _,r in recent)
    elif recent_warm and circ=="pump_off":
        off=[i for i,(_,r) in enumerate(s) if _circuit(r)[0]!="pump_off"]
        edge=off[-1]+1 if off else None
        if edge is not None and 0<edge<len(s) and _circuit(s[edge-1][1])[0]=="available":
            old=[_local(r) for _,r in s[max(0,edge-3):edge]]
            old=[v for v in old if v is not None]
            post=[_local(r) for _,r in s[edge:]]
            if (len(old)>=2 and len(post)>=3 and all(v is not None for v in post)
                    and max(old)>=WARM_SURFACE_MARGIN_C and post[0]-post[-1]>=1
                    and conditions=="known_clear"):
                phase,confidence="residual_emitter_heat_supported","medium"
                training["residual"]=True
        if phase=="unclassified":
            phase,confidence="warm_emitter_after_pump_off_origin_unknown","low"
    elif recent_warm:
        phase,confidence="warm_local_emitter_input_unknown","low"
    elif trend=="warming":
        phase,confidence="net_room_warming_source_unattributed","medium"
    elif trend=="cooling":
        all_off=all(_circuit(r)[0]=="pump_off" for _,r in s)
        throughout=[_local(r) for _,r in s]
        exterior=[_fresh(r,"outdoor_c","outdoor_age_s",ROOM_MAX_AGE_S,-40,55) for _,r in s]
        roomtemp=[_fresh(r,"room_c","room_age_s",ROOM_MAX_AGE_S,5,35) for _,r in s]
        outside_colder=all(e is not None and a is not None and a-e>=2 for e,a in zip(exterior,roomtemp))
        if (all_off and conditions=="known_clear" and outside_colder and
            all(m is not None and abs(m)<=COOL_SURFACE_MARGIN_C for m in throughout)):
            phase,confidence="passive_cooling_supported","medium"
            training["passive_cooling"]=True
        else:
            phase,confidence="net_room_cooling_cause_unattributed","medium"
    elif trend=="stable_or_below_resolution":
        phase,confidence="stable_or_below_resolution","medium"
    if discontinuity:
        phase,confidence="transient_excluded","low"
        trend,rate="uncertain_transient",None
        training=dict.fromkeys(training,False)
    return {"schema":1,"phase":phase,"confidence":confidence,"demand":demand,
            "circuit_availability":circ,"circuit_kw_estimated":kw,
            "room_kw":None,"local_emitter_evidence":local,"room_trend":trend,
            "comfort_status":comfort,"policy_deficit_c":gap,"discontinuity":discontinuity,
            "delivery_diagnostic":_delivery_diagnostic(s,comfort,local,discontinuity),
            "room_trend_c_per_h":rate,"training_eligible":training,
            "condition_status":conditions,"known_confounders":flags,
            "sample_count":len(s),"duration_s":round(now-s[0][0],3)}
