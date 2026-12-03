"""Observational comparison of complete burner cycles at different Wilo settings."""
from statistics import median

MAX_CYCLES = 72
METRICS = ("flow", "delta", "signed_kw", "electric_pump_w", "head_m", "rpm",
           "comfort_deficit_c", "estimated_fuel_l_h", "cycle_duration_minutes")


def initial_room_state(now, sample, previous):
    """Measure observed temperature change in a contiguous preceding 5–10 min window."""
    for then,old in reversed(previous):
        if (old["ecs"]!=0 or old["mode"]!=sample["mode"] or old["setpoint_pct"]!=sample["setpoint_pct"]
            or old["rooms"].keys()!=sample["rooms"].keys()
            or any(room["target"]!=old["rooms"][eid]["target"] for eid,room in sample["rooms"].items())):
            return None
        elapsed=now-then
        if 300<=elapsed<=600:
            return {eid:[room["target"]-room["temp"],(room["temp"]-old["rooms"][eid]["temp"])*3600/elapsed]
                    for eid,room in sample["rooms"].items()}
    return None


def solar_context(samples):
    elevations=[sample.get("sun_elevation") for sample in samples]
    clouds=[sample.get("cloud_coverage") for sample in samples]
    if any(value is None for value in elevations):
        return None
    if max(elevations)<=0:
        return {"period":"night"}
    if min(elevations)<=0 or any(value is None for value in clouds):
        return None
    return {"period":"day","elevation":median(elevations),"cloud":median(clouds)}


def cycle_context(samples, initial):
    """Keep only complete thermostat targets/demands and a constant observed setting."""
    first = samples[0]
    rooms = first["rooms"]
    reference = {eid:(room["target"],room["action"]) for eid,room in rooms.items()}
    mode, setting = first["mode"],first["setpoint_pct"]
    if not reference or None in (mode,setting,first.get("life")) or len(reference)<.8*first.get("rooms_expected",0):
        return None
    life = first["life"]
    for sample in samples:
        if (sample["mode"]!=mode or sample["setpoint_pct"]!=setting or sample["pump"]!=1
            or not sample.get("heartbeat_confirmed") or sample.get("life") is None or sample["life"]<life
            or sample.get("rooms_expected")!=first.get("rooms_expected")
            or {eid:(room["target"],room["action"]) for eid,room in sample["rooms"].items()}!=reference):
            return None
        life = sample["life"]
    if life==first["life"]:
        return None
    solar=solar_context(samples)
    if not initial or solar is None:
        return None
    return {"mode":mode,"setpoint_pct":setting,"initial":initial,"solar":solar,
            "demand":[[eid,*reference[eid]] for eid in sorted(reference)]}


def eligible(cycle):
    regime=cycle.get("wilo_observation") or {}
    if (not regime.get("initial") or not regime.get("solar") or cycle.get("context")!="heating_only"
        or cycle.get("boiler_start_c") is None or cycle.get("boiler_next_start_c") is None
        or cycle.get("electric_ecs_context")!="off" or cycle["heat_coverage"]<.9 or cycle["fuel_coverage"]<.9):
        return False
    means = cycle["observed_means"]
    fields = ("outdoor","supply","target_departure","flow","delta","electric_pump_w",
              "head_m","rpm","comfort_deficit_c")
    coverage = cycle["mean_coverage_seconds"]
    return all(key in means and coverage.get(key,0)>=.9*cycle["duration_s"] for key in fields)


def comparable_context(first,second):
    a,b=first["initial"],second["initial"]
    if a.keys()!=b.keys() or any(abs(a[eid][0]-b[eid][0])>.3 or abs(a[eid][1]-b[eid][1])>.5 for eid in a):
        return False
    a,b=first["solar"],second["solar"]
    return a["period"]==b["period"] and (a["period"]=="night"
        or (abs(a["elevation"]-b["elevation"])<=5 and abs(a["cloud"]-b["cloud"])<=15))


def comparisons(cycles):
    """Match disjoint pairs, with consistent demand and comparable weather and water temperatures."""
    recent = cycles[-MAX_CYCLES:]
    candidates = [cycle for cycle in recent if eligible(cycle)]
    groups = {}
    while candidates:
        cycle = candidates.pop(0)
        regime = cycle["wilo_observation"]
        ref = cycle["observed_means"]
        matches = []
        for other in candidates:
            state, observed = other["wilo_observation"],other["observed_means"]
            if (state["mode"]!=regime["mode"] or state["setpoint_pct"]==regime["setpoint_pct"]
                or state["demand"]!=regime["demand"] or not comparable_context(regime,state)
                or max(cycle["duration_s"],other["duration_s"])>2*min(cycle["duration_s"],other["duration_s"])):
                continue
            weather = abs(ref["outdoor"]-observed["outdoor"])
            departure = abs(ref["supply"]-observed["supply"])
            request = abs(ref["target_departure"]-observed["target_departure"])
            boiler = max(abs(cycle[key]-other[key]) for key in ("boiler_start_c","boiler_next_start_c"))
            if weather<=2 and departure<=3 and request<=2 and boiler<=3:
                matches.append((weather+departure+request+boiler,other["start"],other))
        if not matches:
            continue
        _,_,other = min(matches,key=lambda match:match[:2])
        candidates.remove(other)
        low,high = sorted((cycle,other),key=lambda c:c["wilo_observation"]["setpoint_pct"])
        key = (regime["mode"],low["wilo_observation"]["setpoint_pct"],high["wilo_observation"]["setpoint_pct"])
        groups.setdefault(key,[]).append((low,high))
    return {"scope":"paired_observed_burner_cycles","control":False,"causal":False,
            "cycles_examined":len(recent),"eligible_cycles":sum(eligible(c) for c in recent),
            "comparisons":[{"mode":mode,"low_setpoint_pct":low,"high_setpoint_pct":high,"pairs":len(pairs),
                "median_high_minus_low":{metric:round(median(metric_value(b,metric)-metric_value(a,metric)
                    for a,b in pairs),3) for metric in METRICS}}
                for (mode,low,high),pairs in sorted(groups.items())]}


def metric_value(cycle, metric):
    if metric=="cycle_duration_minutes":
        return cycle["duration_s"]/60
    if metric=="estimated_fuel_l_h":
        return cycle["fuel_l_observed"]*3600/(cycle["duration_s"]*cycle["fuel_coverage"])
    if metric=="signed_kw":
        return cycle["signed_kwh_observed"]*3600/(cycle["duration_s"]*cycle["heat_coverage"])
    return cycle["observed_means"][metric]
