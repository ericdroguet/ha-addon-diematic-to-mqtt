"""Use only forecasts available during replay, never observed future weather."""
from statistics import median

import house_control as h
import thermal
import weather_forecast as wx


def forecast(clean, now, deadline):
    # The series stores mean radiation for the preceding hour. Never use a
    # bucket straddling the deadline as evidence for an earlier start.
    if not now < deadline <= now+12600:
        return None
    try:
        sample = wx.sample(clean, now, deadline)
    except (TypeError, AttributeError, ValueError, OverflowError):
        return None
    if not sample:
        return None
    temp = thermal.bounded(sample.get("temp"), -40, 55)
    if temp is None:
        return None
    ghi = thermal.bounded(sample.get("ghi"), 0, 1500) if deadline % 3600 == 0 else None
    return dict(outside=temp, ghi=ghi, issued=sample["retrieved_at"], deadline=deadline)


def attach(samples, snapshots):
    """Match historic programme starts to the last snapshot at least 3 h ahead."""
    archive = wx.ArchiveForecasts()
    previous = None
    for at, clean in snapshots:
        if previous is not None and at <= previous:
            raise ValueError("archives météo hors ordre")
        previous = at
        archive.restore(clean, at)
        for sample in samples:
            deadline = sample["scheduled"]
            if 10800 <= deadline-at <= 12600:
                sample["weather"] = forecast(clean, at, deadline)
    return samples


def adjust(days, base, current, now, rising, warming):
    result = dict(adjustment_s=0, solar_s=0, reason="prevision_indisponible")
    if not current:
        return result
    matches = []
    for s in days.values():
        past = s.get("weather") or {}
        if not isinstance(past, dict):
            continue
        issued = thermal.numeric(past.get("issued"))
        temp = thermal.bounded(past.get("outside"), -40, 55)
        if (temp is not None and abs(temp-current["outside"]) <= 2
                and issued is not None and thermal.numeric(past.get("deadline")) is not None
                and past["deadline"] == s.get("scheduled")
                and s["start"]-600 <= past.get("deadline", 0) <= s["start"]
                and s["start"]-7*3600 <= issued <= s["start"]-10800):
            matches.append((s["end"]-s["start"], thermal.bounded(past.get("ghi"), 0, 1500)))
    result.update(outside=current["outside"], ghi=current["ghi"], matching_days=len(matches),
                  reason="historique_meteo_insuffisant")
    if len(matches) < 3:
        return result
    # A cold analogue can advance the trial. A mild forecast alone cannot
    # postpone it, especially when past sunny mornings dominate the sample.
    earlier = min(1800, max(0, round(median(d for d,_ in matches)-base)))
    result.update(adjustment_s=earlier, reason="temperature_comparable")
    if current["ghi"] is None or current["ghi"] < 150:
        return result
    if rising is None or not now < rising <= current["deadline"]-1800:
        result["reason"] = "soleil_tardif_ou_inconnu"
        return result
    bright = [d for d,g in matches if g is not None and g >= 150]
    dim = [d for d,g in matches if g is not None and g <= 50]
    if len(bright) < 3 or len(dim) < 3 or not warming:
        result["reason"] = "apport_solaire_non_confirme"
        return result
    # Bound any deferral by both the observed contrast and the time left
    # before sunrise. The underlying trial is restricted to the night.
    delay = max(0, min(900, round(median(dim)-median(bright)),
                       round(base+earlier-median(bright)),
                       round(rising-(current["deadline"]-base-earlier)-900)))
    result.update(solar_s=delay, adjustment_s=earlier-delay,
                  reason="apport_solaire_probable" if delay else "gain_solaire_non_etabli")
    return result
