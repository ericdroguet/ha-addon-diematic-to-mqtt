"""Offline morning schedule experiments. No actuator transport."""
from datetime import datetime
from statistics import median

import house_control as h
import circuit_c
import shadow_morning_weather as weather


def mornings(events, *, forecasts=()):
    """Chronological HA changes. A delayed first crossing is an observed delay."""
    previous = pending = None
    samples = []
    for row in events:
        at = h.stamp(row.get("last_updated"))
        attrs = h.a(row)
        goal, temp = h.n(attrs.get("temperature")), h.n(attrs.get("current_temperature"))
        if (at is None or goal is None or temp is None or not 10 <= temp <= 31
                or row.get("state") != "auto" or attrs.get("restored")
                or attrs.get("room_state") != "Normal" or attrs.get("temperature_unit", "°C") != "°C"):
            previous = pending = None
            continue
        if previous and at <= previous[0]:
            raise ValueError("ordre chronologique requis")
        local = datetime.fromtimestamp(at, h.PARIS)
        if pending:
            if goal != pending["target"] or at-pending["start"] > 8*3600:
                pending = None
            elif temp >= goal:
                samples.append(dict(pending, end=at))
                pending = None
        if (previous and previous[1] < goal and at-previous[0] <= 12*3600
                and 4 <= local.hour < 10 and temp < goal and attrs.get("hvac_action") == "heating"):
            slots = h.periods_for({d:attrs.get("schedule_today") for d in h.DAYS},
                                  h.DAYS[local.weekday()])
            for start,_ in slots or ():
                if 0 <= local.hour*60+local.minute-start < 10:
                    scheduled = local.replace(hour=start//60, minute=start%60, second=0, microsecond=0)
                    pending = dict(start=at, target=goal, initial=temp, reduced=previous[1],
                                   scheduled=scheduled.timestamp())
                    break
        previous = at, goal
    return weather.attach(samples, forecasts)


def estimate(samples, now, info, *, current=None, rising=None, warming=False):
    """One vote per completed morning, using only observations known by now."""
    days = {}
    for s in samples:
        if (0 < s["end"]-s["start"] <= 8*3600 and now-30*86400 <= s["start"] < s["end"] < now
                and s["target"] == info["next_target"] and s["reduced"] == info["target"]
                and abs(s["initial"]-info["temperature"]) <= .300001):
            days[datetime.fromtimestamp(s["start"], h.PARIS).date()] = s
    if len(days) < 3:
        return dict(reason="matins_comparables_insuffisants", mornings=len(days))
    duration = median(s["end"]-s["start"] for s in days.values())
    context = weather.adjust(days, duration, current, now, rising, warming)
    adjusted = max(0, round(duration)+context["adjustment_s"])
    lead = min(circuit_c.MAX_TRIAL_SECONDS, adjusted)
    return dict(mornings=len(days), median_s=round(duration), lead_s=lead,
                weather=context, capped=adjusted > circuit_c.MAX_TRIAL_SECONDS, start_at=info["next_at"]-lead,
                reason="attente_du_depart" if info["remaining_s"] > lead else "depart_possible")


class Morning:
    """Virtual target leases expire on the original schedule boundary."""
    def __init__(self, history):
        if not set(history).issubset(h.DANFOSS):
            raise ValueError("zone inconnue")
        self.history = history
        self.trends = {}
        self.targets = {}
        self.events = []
        self.last_poll = None

    def forecast(self, rows, predictions, clocks, now, record, *, clean):
        proposals = {}
        for eid, samples in self.history.items():
            info = predictions.get(eid, {})
            at = info.get("next_at")
            row = rows.get(eid, {})
            if (not at or not 4 <= datetime.fromtimestamp(at, h.PARIS).hour < 10
                    or info["remaining_s"] > circuit_c.MAX_TRIAL_SECONDS+1800
                    or clocks[eid]["issue"] or (row.get("context") or {}).get("user_id")
                    or h.a(row).get("hvac_action") != "idle" or info["next_target"] > 21.5):
                if record:
                    self.trends.pop(eid, None)
                continue
            if not info["deficit"]:
                if record:
                    self.trends.pop(eid, None)
                proposals[eid] = dict(reason="cible_deja_atteinte")
                continue
            stamp = h.stamp(row["last_reported"])
            signature = (at, info["next_target"], info["target"])
            series = [p for p in self.trends.get(eid, []) if p[2] == signature and 0 <= stamp-p[0] <= 1800]
            if series and stamp-series[-1][0] > 900:
                series = []
            if not series or stamp > series[-1][0]:
                series.append((stamp, info["temperature"], signature))
            if record:
                self.trends[eid] = series
            sun = h.fresh(rows, "sun.sun", now, 1800)
            rising = h.stamp(h.a(sun).get("next_rising")) if sun.get("state") == "below_horizon" and not h.a(sun).get("restored") else None
            warming = (stamp-series[0][0] >= 900 and clocks[eid]["reports"] >= 2
                       and info["temperature"]-series[0][1] >= .099999)
            plan = estimate(samples, now, info, current=weather.forecast(clean, now, at),
                            rising=rising, warming=warming)
            proposals[eid] = plan
            if plan["reason"] != "depart_possible":
                continue
            info["protect"] = True
            if stamp-series[0][0] < 900 or clocks[eid]["reports"] < 2:
                plan["reason"] = "tendance_a_confirmer"
            elif info["temperature"]-series[0][1] >= .199999 and at-now > 900:
                plan["reason"] = "remontee_sans_demande"
            else:
                plan.update(target=info["next_target"], until=at)
        return proposals

    def advance(self, controller, rows, now, plans):
        state = controller.data.get("morning_replay", {})
        log = [dict(e) for e in state.get("events", [])]
        continuous = self.last_poll is not None and 0 < now-self.last_poll <= 180
        self.last_poll = now
        active = state.get("active", {})
        last = controller.last
        can_run = (controller.authorized and not controller.error and controller.data["phase"] == "idle"
                   and not controller.unresolved_incidents() and not controller.stop_c
                   and not last.get("order") and controller.flow_ready is not None
                   and not controller.wilo_recovery_pending and last.get("circuit")
                   and last["hydraulic"]["flow"] >= circuit_c.MIN_FLOW
                   and not controller.wilo_hydraulic_pending and controller.resumed
                   and not controller.data.get("circuit_c", {}).get("day", {}).get("retained_comfort")
                   and last["hydraulic"]["valid"] and last["circuit"]["supply"] >= 43
                   and h.sunlight(last.get("weather", {})) == "nuit"
                   and controller.data.get("pump_experiment", {}).get("phase") not in
                   ("trial", "returning", "uncertain"))
        next_active = {}
        for eid, lease in active.items():
            reason = None
            row = rows.get(eid, {})
            info = controller.outlook.get(eid, {})
            if not continuous or eid not in self.history:
                reason = "interruption"
            elif now >= lease["until"]:
                reason = "relais_programme"
            elif (not can_run or info.get("next_at") != lease["until"]
                  or info.get("next_target") != lease["target"]
                  or info.get("target") != lease["baseline"]
                  or controller.explanation["publications"][eid]["issue"]
                  or (row.get("context") or {}).get("user_id")):
                reason = "interruption"
            elif info["temperature"] >= lease["target"]:
                reason = "cible_atteinte"
            if reason:
                log = log + [dict(lease, ended=now, reason=reason)]
            else:
                next_active[eid] = lease
        if can_run:
            for eid, plan in plans.items():
                if ("until" not in plan or eid in active or any(
                        e["eid"] == eid and e["until"] == plan["until"] for e in log)):
                    continue
                next_active[eid] = dict(eid=eid, start=now, until=plan["until"], target=plan["target"],
                                         baseline=controller.outlook[eid]["target"])
        # Score the first fresh publication at the scheduled time, even
        # after an early stop. No attribution of a temperature to the model.
        for event in log:
            if "assessment" in event or now < event["until"]:
                continue
            eid = event["eid"]
            info = controller.outlook.get(eid, {})
            stamp = h.stamp(rows.get(eid, {}).get("last_reported"))
            if (event["reason"] == "interruption" or now-event["until"] > 600):
                event["assessment"] = "non_concluant"
            elif (stamp is not None and stamp >= event["until"] and info.get("target") == event["target"]
                  and not controller.explanation["publications"][eid]["issue"]):
                event["gap_at_schedule"] = round(event["target"]-info["temperature"], 2)
                event["assessment"] = "atteinte" if event["gap_at_schedule"] <= 0 else "deficit"
        self.targets = {eid:v["target"] for eid,v in next_active.items()}
        self.events = log[-100:]
        if active != next_active or self.events != state.get("events", []):
            controller.store(morning_replay=dict(active=next_active, events=self.events))
