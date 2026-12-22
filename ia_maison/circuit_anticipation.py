"""Forecast inputs for the one circuit C policy. No device I/O."""
from datetime import datetime, timedelta
from math import isfinite

import weather_forecast


def valid(value, low=-40., high=55.):
    return type(value) in (float, int) and isfinite(value) and low <= value <= high


def forecast_temperatures(clean, now):
    """Use one local forecast issue, never the outdoor probe as the model anchor."""
    try:
        samples = [weather_forecast.sample(clean, now, now + h*3600) or {}
                   for h in (0, 1, 2, 3, 6)]
        temps = [sample.get("temp") for sample in samples]
        if all(valid(t) for t in temps):
            return temps
    except (TypeError, ValueError, AttributeError, OverflowError):
        pass
    return None


def weather_bias(weather, outside, rooms):
    temps = weather.get("forecast_c")
    if len(rooms) < 8 or not valid(outside):
        return 0.
    if not isinstance(temps, list) or len(temps) != 5 or not all(valid(t) for t in temps):
        # Do not treat a difference between the model and the real outdoor
        # sensor as a forecast trend when the hourly series is unavailable.
        return 0.
    change = sum(w*(t-temps[0]) for w,t in zip((.35,.30,.20,.15),temps[1:]))
    bias = max(-1.5, min(1.5, .12*(10-outside)-.30*change))
    if bias < 0:
        worst = max(r["gap"] for r in rooms.values())
        bias *= max(.25, 1. - .5*max(0., worst-.5))
    return round(bias, 3)


def next_change(schedule, now, tz, days, periods_for):
    """Find a genuine switch in the next two hours, merging contiguous midnights."""
    local = datetime.fromtimestamp(now, tz)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0, fold=0)
    intervals = []
    for offset in (0, 1):
        day = midnight + timedelta(days=offset)
        periods = periods_for(schedule, days[day.weekday()])
        if periods is None:
            return None
        for start, end in periods:
            t, u = (day + timedelta(minutes=m) for m in (start, end))
            # Ambiguous or non-existent local times cannot authorize anticipation.
            if any(d.utcoffset() != d.replace(fold=1).utcoffset() for d in (t,u)):
                return None
            if intervals and t.timestamp() == intervals[-1][1]:
                intervals[-1] = (intervals[-1][0], u.timestamp())
            else:
                intervals.append((t.timestamp(), u.timestamp()))
    for t, u in intervals:
        if t <= now < u:
            return "setback", (u-now)/60
        if t > now:
            return "preheat", (t-now)/60
    return None


def project(rooms, rows, now, tz, days, periods_for):
    """Only alter the demand score. Actual readings/targets continue to govern comfort."""
    changes = {}
    for eid, room in rooms.items():
        attr = rows.get(eid, {}).get("attributes", {})
        high, low = attr.get("at_home_setpoint"), attr.get("away_setpoint")
        if (room.get("local_override") or not valid(high, 5, 24) or not valid(low, 5, 24)
                or high <= low+.3 or attr.get("temperature") != room["target"]):
            continue
        change = next_change(attr.get("schedule"), now, tz, days, periods_for)
        if not change:
            continue
        kind, minutes = change
        goal, gap = room["target"], room["gap"]
        if kind == "preheat" and goal == low and 0 < minutes < 120:
            value = max(0., high-goal+gap)*(1.-minutes/120)
            if value <= max(0.,gap)+.05:
                continue
        elif kind == "setback" and goal == high and 0 < minutes < 45:
            value = max(0., low-goal+gap, gap*(.35+.65*minutes/45))
            if value >= gap-.05:
                continue
        else:
            continue
        room["forecast_gap"] = round(value, 3)
        changes[eid] = {"kind":kind, "minutes":round(minutes,1), "forecast_gap":room["forecast_gap"]}
    return changes
