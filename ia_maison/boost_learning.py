"""Compare completed room recoveries. Durations are seconds unless named minutes."""
from bisect import bisect_left

MINUTE = 60
FOLLOW_UP = 90 * MINUTE
MAX_REPORT_GAP = 12 * MINUTE
EDGE_ALLOWANCE = 6 * MINUTE
BAND = .2
PER_ROOM_KIND = 8


def number(value):
    return type(value) in (float, int) and -1e15 < value < 1e15


def comparable(a, b):
    if not isinstance(a, dict) or not isinstance(b, dict):
        return False
    for key in ("zone", "slot", "gains", "source", "trigger", "regime"):
        if key in ("trigger", "regime") and key not in a and key not in b:
            continue
        value = a.get(key)
        if (not isinstance(value, str) or not value.strip() or value != b.get(key)
            or value.strip().lower() in ("unknown", "inconnu", "unavailable")):
            return False
    if type(a.get("heat")) is not bool or a["heat"] is not b.get("heat"):
        return False
    for key in ("demand", "local_heat"):
        if a.get(key) != b.get(key):
            return False
    for key, tolerance in (("goal", 0), ("temp", .3), ("slope", .2), ("supply", 5), ("outside", 2)):
        if key == "outside" and a.get(key) is None and b.get(key) is None:
            continue
        if not number(a.get(key)) or not number(b.get(key)) or abs(a[key]-b[key]) > tolerance+1e-8:
            return False
    return True


def finished(episode, kind, now):
    if (not isinstance(episode, dict) or episode.get("kind") != kind or episode.get("complete") is not True
        or (kind == "boost" and episode.get("confirmed") is not True)
        or not all(number(episode.get(k)) for k in ("start", "returned_at", "end"))):
        return False
    start, returned, end = (episode[k] for k in ("start", "returned_at", "end"))
    if kind == "boost":
        sent = episode.get("sent_at", start)
        confirmed = episode.get("confirmed_at", sent)
        if not number(sent) or not number(confirmed) or not start <= sent <= confirmed < returned:
            return False
    return start < returned <= end-FOLLOW_UP and end <= now


def temperature_at(points, times, when):
    index = bisect_left(times, when)
    if index == 0:
        return points[0][1]
    if index == len(points):
        return points[-1][1]
    t0, v0 = points[index-1]
    t1, v1 = points[index]
    return v0 + (v1-v0) * (when-t0)/(t1-t0)


def metrics(episode, duration):
    # A native recovery has no actual override. Use the same elapsed time
    # to split native and boosted curves, including the same +30/+90 horizons.
    start = episode["start"]
    anchor = start + duration
    finish = anchor + FOLLOW_UP
    if finish > episode["end"]:
        return None
    samples = episode.get("samples")
    if not isinstance(samples, (list, tuple)) or len(samples) > 256:
        return None
    points = []
    previous = None
    for point in samples:
        if not isinstance(point, (tuple, list)) or len(point) != 2 or not all(number(x) for x in point):
            return None
        when, temp = point
        if not 5 <= temp <= 35 or when > episode["end"] or (previous is not None and when <= previous):
            return None
        previous = when
        if start-EDGE_ALLOWANCE <= when <= finish+EDGE_ALLOWANCE:
            if points and when-points[-1][0] > MAX_REPORT_GAP:
                return None
            points.append((when, temp))
    if (len(points) < 3 or abs(points[0][0]-start) > EDGE_ALLOWANCE
        or abs(points[-1][0]-finish) > EDGE_ALLOWANCE):
        return None
    times = [point[0] for point in points]
    def at(t):
        return temperature_at(points, times, t)

    goal = episode["context"]["goal"]
    # Count distinct observed reports for sustained comfort. Interpolation only
    # aligns the comparison boundaries and estimates the area's integral.
    if abs(at(start)-episode["context"]["temp"]) > .3+1e-8:
        return None
    curve = [(start, at(start)), *((t,v) for t,v in points if start<t<finish), (finish, at(finish))]
    area = 0.
    for (t0,v0), (t1,v1) in zip(curve,curve[1:]):
        area += .5*(max(0.,goal-v0)+max(0.,goal-v1))*(t1-t0)/3600
    entered = None
    reports = 0
    delay = None
    for t, temp in points:
        if not start <= t <= finish:
            continue
        if abs(temp-goal) <= BAND+1e-8:
            if entered is None:
                entered = t
            reports += 1
            if delay is None and reports >= 3 and t-entered >= 10*MINUTE:
                delay = (entered-start)/MINUTE
        else:
            entered, reports = None, 0
    return {
        "minutes_to_band":delay, "deficit_degree_hours":round(area, 4),
        "overshoot":round(max(0.,max(v for _,v in curve)-goal), 3),
        "post_overshoot":round(max(0.,at(anchor)-goal,max(v-goal for t,v in curve if t>=anchor)), 3),
        "at_start":at(start), "at_return":at(anchor), "at_30":at(anchor+30*MINUTE), "at_90":at(finish),
    }


def classify(a, b, goal):
    if a["overshoot"] > BAND and a["overshoot"]-b["overshoot"] >= BAND-1e-8:
        return "depassement_observe"
    da, db = a["minutes_to_band"], b["minutes_to_band"]
    if goal-a["at_90"] > BAND+1e-8:
        if (b["at_90"]-b["at_30"] >= BAND-1e-8
            and abs((a["at_90"]-a["at_start"])-(b["at_90"]-b["at_start"])) < BAND):
            return "sans_benefice_mesurable"
        return "rechauffement_insuffisant"
    saved = b["deficit_degree_hours"]-a["deficit_degree_hours"]
    if (da is not None and (db is None or db-da >= 10) and saved >= .08
        and a["overshoot"] <= b["overshoot"]+.1):
        return "utile"
    if abs(saved) <= .15 and abs(a["at_90"]-b["at_90"]) <= BAND+1e-8:
        return "sans_benefice_mesurable"
    return "non_concluant"


def overlaps(episode, other):
    return episode["start"] <= other["end"] and other["start"] <= episode["end"]


def _comparison(boost, natives):
    # Prefer references already complete at onset. Select using only
    # pre-treatment covariates and dates, independently of the outcome.
    context = boost["context"]
    duration = boost["returned_at"]-boost["start"]
    treated = metrics(boost, duration)
    if treated is None:
        return {"result":"non_concluant","reason":"courbe_boost_incomplete"}, None
    def distance(native):
        c = native["context"]
        return (native["end"] > boost["start"],
                abs(context["temp"]-c["temp"])/.3 + abs(context["slope"]-c["slope"])/.2
                + abs(context["supply"]-c["supply"])/5,
                abs(native["start"]-boost["start"]), native["start"])

    candidates = (ep for ep in natives if comparable(context, ep.get("context")) and not overlaps(ep, boost))
    for native in sorted(candidates, key=distance):
        untreated = metrics(native, duration)
        if untreated is None:
            continue
        verdict = classify(treated, untreated, context["goal"])
        return {"result":verdict, "reason":"comparaison_native_appariee",
                "boost_start":boost["start"], "native_start":native["start"],
                "boost":treated, "native":untreated}, native
    return {"result":"non_concluant","reason":"reference_native_comparable_absente"}, None


def assess(boost, episodes, now):
    if not finished(boost, "boost", now) or not comparable(boost.get("context"), boost.get("context")):
        return {"result":"non_concluant","reason":"episode_incomplet_ou_contexte_inconnu"}
    return _comparison(boost, [e for e in episodes if finished(e, "native", now)])[0]


def longer_supported(boost, result, default_minutes):
    c = boost["context"]
    a, b = result["boost"], result["native"]
    if (c["heat"] is not True or c.get("demand") not in (True,"heating")
        or c.get("local_heat") is False
        or boost["returned_at"]-boost.get("confirmed_at", boost["start"])
                < (boost.get("planned_minutes",default_minutes)-2)*MINUTE):
        return False
    # Heating water and a requesting head do not establish local delivery.
    # An observed room response in excess of the comparable native rise is
    # an indirect signal only. Never call it a heat/power measurement.
    gain = a["at_30"]-a["at_start"]
    native_gain = b["at_30"]-b["at_start"]
    return (a["minutes_to_band"] is None and b["minutes_to_band"] is None and b["at_90"]-b["at_30"] < BAND
            and (c.get("local_heat") is True or
                 (a["at_return"]-a["at_start"] >= .1-1e-8 and gain >= BAND-1e-8
                  and gain-native_gain >= BAND-1e-8)))


def recommend(context, episodes, now, default_minutes=20, max_minutes=20):
    cap = min(max_minutes, 20)
    default = min(default_minutes, cap)
    policy = {"action":"normal", "minutes":default, "previous_minutes":default,
              "pairs":0, "reason":"references_repetees_insuffisantes", "evidence":[]}
    if not comparable(context, context):
        return policy
    history = [e for e in episodes if isinstance(e, dict) and comparable(context, e.get("context"))]
    def recent(kind):
        valid = (e for e in history if finished(e, kind, now))
        return sorted(valid, key=lambda e:e["end"])[-PER_ROOM_KIND:]

    natives = recent("native")
    used = []
    last_pair = None
    # Replay confirmed independent pairs in time order. A single trial at the
    # newly shortened dose cannot reset it to nominal or increase it again.
    for boost in recent("boost"):
        dose = boost.get("planned_minutes", default)
        if not number(dose) or not 0 < dose <= 20 or any(overlaps(boost, e) for e in used):
            continue
        if (dose < policy["minutes"] or dose == policy["minutes"] and policy["action"] in ("shorten","lengthen")):
            policy.update(action="normal", minutes=min(dose, cap), previous_minutes=dose,
                          reason="maintien_derniere_duree_commandee")
        available = [n for n in natives if all(not overlaps(n, e) for e in used)]
        result, native = _comparison(boost, available)
        if native is None:
            last_pair = None
            continue
        used.extend((boost, native))
        evidence = {k:result[k] for k in ("boost_start", "native_start", "result")}
        policy["evidence"] = (policy["evidence"] + [evidence])[-2:]
        policy["pairs"] = len(policy["evidence"])
        previous = last_pair
        last_pair = (dose, boost, result)
        verdict = result["result"]
        if not previous or previous[0] != dose or previous[2]["result"] != verdict:
            continue
        if verdict == "depassement_observe":
            if dose <= 5:
                policy.update(action="avoid", minutes=0, previous_minutes=dose,
                              reason="depassement_supplementaire_repete")
            elif policy["minutes"] >= max(5, dose-2):
                policy.update(action="shorten", minutes=min(cap, max(5, dose-2)), previous_minutes=dose,
                              reason="depassement_supplementaire_repete")
        elif verdict == "sans_benefice_mesurable":
            policy.update(action="avoid", minutes=0, previous_minutes=dose, reason="benefice_non_mesurable_repete")
        elif verdict == "rechauffement_insuffisant" and policy["minutes"] == dose:
            if (dose < cap and longer_supported(previous[1], previous[2], default)
                           and longer_supported(boost, result, default)):
                policy.update(action="lengthen", minutes=min(cap, dose+2), previous_minutes=dose,
                              reason="deficit_persistant_reponse_locale_repetee")
            else:
                policy.update(action="normal", minutes=min(cap, dose), previous_minutes=dose,
                              reason="allongement_non_etaye_ou_plafond_atteint")
    return policy
