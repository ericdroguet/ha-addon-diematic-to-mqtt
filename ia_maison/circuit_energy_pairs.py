"""Match observed burner cycles for an ambient-source circuit C trial."""
import math

from wilo_observation import comparable_context

# A reference spans at most three hours. Keep a bounded projection for deferred
# comparisons across restarts, without carrying sample traces into the journal.
MAX_REFERENCE = 180
MEASURES = ("start", "next_start", "duration_s", "on_s", "off_s", "boiler_stop_c",
            "boiler_peak_c", "fuel_l_observed", "fuel_coverage")


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _project(cycles):
    """Project complete hydraulic summaries without their raw traces."""
    for cycle in cycles:
        observed = cycle.get("wilo_observation")
        if (not isinstance(observed, dict) or not all(number(cycle.get(k)) for k in MEASURES)
            or cycle.get("peak_complete") is not True or cycle.get("wilo_settings_changed") is not False
            or cycle.get("context") != "heating_only" or cycle.get("electric_ecs_context") != "off"
            or type(cycle.get("room_target_changes")) is not int or cycle["room_target_changes"] != 0
            or type(cycle.get("fuel_counter_discontinuities")) is not int or cycle["fuel_counter_discontinuities"] != 0):
            continue
        means, coverage = cycle.get("observed_means"), cycle.get("mean_coverage_seconds")
        if not isinstance(means, dict) or not isinstance(coverage, dict):
            continue
        outdoor, seconds = means.get("outdoor"), coverage.get("outdoor")
        if (not number(outdoor) or not number(seconds) or seconds < .9 * cycle["duration_s"]
            or not number(cycle.get("heat_coverage")) or cycle["heat_coverage"] < .9):
            continue
        yield {**{k:cycle[k] for k in MEASURES}, "outdoor":outdoor, "observed":observed}


def pack_reference(cycles):
    return list(_project(cycles))[-MAX_REFERENCE:]


def usable(cycle, context):
    """Check a saved reference by the same rules as a current observation."""
    if not isinstance(cycle, dict) or not all(number(cycle.get(k)) for k in (*MEASURES, "outdoor")):
        return False
    duration = cycle["duration_s"]
    if (duration <= 0 or not math.isclose(duration, cycle["next_start"] - cycle["start"])
        or not math.isclose(duration, cycle["on_s"] + cycle["off_s"])
        or min(cycle["on_s"],cycle["off_s"]) <= 0 or cycle["fuel_l_observed"] < 0
        or not .9 <= cycle["fuel_coverage"] <= 1.000001):
        return False
    observed = cycle.get("observed")
    if not isinstance(observed, dict):
        return False
    setting = [observed.get("mode"), observed.get("setpoint_pct")]
    if not all(map(number,setting)) or setting != context.get("hydraulic"):
        return False
    solar = observed.get("solar")
    if not isinstance(solar, dict):
        return False
    if context["sun"] == "nuit":
        if solar.get("period") != "night":
            return False
    elif (context["sun"] not in ("faible", "ensoleille") or solar.get("period") != "day"
          or not number(solar.get("elevation")) or not 0 < solar["elevation"] <= 90
          or not number(solar.get("cloud")) or not 0 <= solar["cloud"] <= 100):
        return False
    initial, demand = observed.get("initial"), observed.get("demand")
    if not isinstance(initial, dict) or not initial or not isinstance(demand, list):
        return False
    if not all(isinstance(row, list) and len(row)==3 and isinstance(row[0], str)
               and number(row[1]) and row[2] in ("heating","idle","off") for row in demand):
        return False
    targets = {room: target for room,target,_ in demand}
    return (len(targets) == len(demand) and initial.keys() == targets.keys()
            and all(targets.get(room) == goal for room,goal in context["goals"].items())
            and all(isinstance(pair, list) and len(pair)==2 and all(map(number,pair)) for pair in initial.values()))


def _cohort(cycles, context):
    result = []
    last_end = None
    for cycle in sorted((c for c in cycles if usable(c,context)), key=lambda c:c["start"]):
        if last_end is not None and cycle["start"] < last_end:
            continue
        regime = cycle["observed"]
        # The head supplies native target/demand. Only the trial's external
        # source assesses temperature in a room configured for that source.
        initial = {eid:v for eid,v in regime["initial"].items() if eid not in context["comfort_sources"]}
        result.append((cycle, {**regime, "initial":initial}))
        last_end = cycle["next_start"]
    return result


def reference_in_context(cycles, context):
    return [cycle for cycle,_ in _cohort(pack_reference(cycles),context)]


def paired_cycles(reference, after, context):
    """Find disjoint before/after pairs without using fuel or burner times to match."""
    if not isinstance(reference, list):
        return [], []
    before = _cohort(reference[-MAX_REFERENCE:],context)
    later = _cohort(_project(after),context)
    neighbors = []
    for lhs, existing in before:
        matches = []
        for i,(rhs, current) in enumerate(later):
            distance = abs(lhs["outdoor"]-rhs["outdoor"])
            if (lhs["next_start"] <= rhs["start"] and distance <= 2 and existing["demand"] == current["demand"]
                and comparable_context(existing,current)):
                matches.append((distance,i))
        neighbors.append([i for _,i in sorted(matches)])

    # An outside temperature near the edge can make one cycle the only match
    # for a later baseline. Reassign earlier pairs when that enables another.
    matched = {}
    def assign(i, visited):
        for j in neighbors[i]:
            if j not in visited:
                visited.add(j)
                if j not in matched or assign(matched[j], visited):
                    matched[j] = i
                    return True
        return False

    for i in range(len(before)):
        assign(i, set())
    return ([before[i][0] for i in matched.values()], [later[j][0] for j in matched])
