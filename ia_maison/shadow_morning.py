"""Offline morning schedule experiments. No actuator transport."""
from datetime import datetime
from statistics import median

import house_control as h
import circuit_c
import shadow_morning_weather as weather

# One recovery per morning slot. Never displace the scheduled handover.
MAX_PAUSE = 30 * 60
MIN_USEFUL = 5 * 60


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
        self.recovery = {}

    def forecast(self, rows, predictions, clocks, now, record, *, clean):
        proposals = {}
        for eid, samples in self.history.items():
            info = predictions.get(eid, {})
            at = info.get("next_at")
            row = rows.get(eid, {})
            if (not at or not 4 <= datetime.fromtimestamp(at, h.PARIS).hour < 10
                    or info["remaining_s"] > circuit_c.MAX_TRIAL_SECONDS+1800
                    or clocks[eid]["issue"] or (row.get("context") or {}).get("user_id")
                    or (rows.get(h.DANFOSS[eid], {}).get("context") or {}).get("user_id")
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

    @staticmethod
    def _conditions(controller, rows, now):
        """Return permanent veto and transient blocker separately."""
        last = controller.last
        if not controller.authorized or controller.error or controller.stop_c:
            return "regulation_suspendue", None
        if (controller.data["phase"] != "idle" or controller.unresolved_incidents()
                or last.get("order") or controller.data.get("circuit_c", {}).get("day", {}).get("retained_comfort")
                or controller.data.get("pump_experiment", {}).get("phase") in ("trial", "returning", "uncertain")):
            return "autre_action_ou_incident", None
        if h.state(rows, h.HOUSE_MODE) != "schedule" or h.state(rows, h.HOUSE_STATE) not in ("at_home", "asleep"):
            return "absence_ou_mode_modifie", None
        stamp, water = h.modbus_proof(rows, now)
        if not water or stamp > now or water.get("restored"):
            return None, "lecture_diematic_attendue"
        outside = h.n(water.get("ext_temp"))
        if outside is None or outside < 0:
            return "gel_ou_meteo_non_confirmee", None
        if water.get("hot_water_pump") != "off":
            return None, "priorite_ecs_ou_etat_inconnu"
        if not last.get("circuit") or not controller.resumed:
            return None, "circuit_indisponible"
        if last["circuit"]["supply"] < 43:
            return None, "depart_insuffisant"
        if (controller.flow_ready is None or controller.wilo_recovery_pending
                or controller.wilo_hydraulic_pending or not last["hydraulic"]["valid"]
                or last["hydraulic"]["flow"] < circuit_c.MIN_FLOW):
            return None, "circulation_a_requalifier"
        if h.sunlight(last.get("weather", {})) == "inconnu":
            return None, "ensoleillement_inconnu"
        return None, None

    def _renewed(self, eid, controller, rows, since):
        """Two distinct room, circulation and boiler readings after the pause."""
        flow = controller.flow_ready
        report = h.stamp(rows[eid].get("last_reported"))
        water = controller.last["circuit"]["stamp"]
        if report is None or min(report, water, flow.acquired_at) <= since:
            return False
        point = (report, water, flow.acquired_at, flow.sequence, controller.last["hydraulic"]["life"])
        first = self.recovery.get(eid)
        if not first or first[0] != flow.session or report-first[1][0] > circuit_c.COMFORT_WINDOW:
            self.recovery[eid] = (flow.session, point)
            return False
        return all(current > previous for current, previous in zip(point, first[1]))

    def advance(self, controller, rows, now, plans):
        state = controller.data.get("morning_replay", {})
        log = [dict(e) for e in state.get("events", [])]
        continuous = self.last_poll is not None and 0 < now-self.last_poll <= 180
        self.last_poll = now
        active = state.get("active", {})
        veto, blocker = self._conditions(controller, rows, now)
        day = h.sunlight(controller.last.get("weather", {})) != "nuit"
        next_active = {}
        for eid, saved in active.items():
            lease = dict(saved)
            plan = plans.setdefault(eid, {})
            info = controller.outlook.get(eid, {})
            row = rows.get(eid, {})
            reason, cause = None, veto
            paused = "pause_at" in lease and "resumed_at" not in lease
            if not continuous or eid not in self.history:
                cause = "continuite_interrompue"
            elif now >= lease["until"]:
                reason = "relais_programme"
            elif (info.get("next_at") != lease["until"] or info.get("next_target") != lease["target"]
                  or info.get("target") != lease["baseline"] or (row.get("context") or {}).get("user_id")
                  or (rows.get(h.DANFOSS[eid], {}).get("context") or {}).get("user_id")
                  or controller.explanation["publications"][eid]["issue"]):
                cause = cause or "programme_ou_mesure_modifie"
            elif info["temperature"] >= lease["target"]:
                reason = "cible_atteinte"
            elif paused and (now-lease["pause_at"] >= MAX_PAUSE or lease["until"]-now < MIN_USEFUL):
                cause = "reprise_hors_delai"
            if not reason and not cause:
                # The sun rising is not itself proof of a useful gain. Recompute
                # demand from the current trend and comparable mornings.
                wait = blocker
                if not wait and (day or paused) and plan.get("until") != lease["until"]:
                    wait = plan.get("reason", "besoin_a_reconfirmer")
                if wait:
                    self.recovery.pop(eid, None)
                    if "resumed_at" in lease:
                        cause = "reprise_deja_utilisee"
                    else:
                        if not paused:
                            lease.update(pause_at=now, pause_reason=wait)
                        lease["pause_cause"] = wait
                elif paused:
                    if self._renewed(eid, controller, rows, lease["pause_at"]):
                        lease.update(resumed_at=now, remaining_at_resume_s=lease["until"]-now)
                        lease.pop("pause_cause", None)
                    else:
                        lease["pause_cause"] = "attente_mesures_renouvelees"
            if reason or cause:
                self.recovery.pop(eid, None)
                log.append(dict(lease, ended=now, reason=reason or "interruption", cause=cause))
                plan.update(status="termine", cause=cause or reason)
            else:
                next_active[eid] = lease
                plan.update(status="pause" if "pause_cause" in lease else "actif",
                            cause=lease.get("pause_cause", "reprise" if "resumed_at" in lease else "anticipation"))
        for eid, plan in plans.items():
            if "until" not in plan or eid in active:
                continue
            if any(e["eid"] == eid and e["until"] == plan["until"] for e in log):
                plan.update(status="termine", cause="creneau_deja_traite")
            elif veto or blocker or plan["until"]-now < MIN_USEFUL:
                plan.update(status="attente", cause=veto or blocker or "delai_insuffisant")
            else:
                next_active[eid] = dict(eid=eid, start=now, until=plan["until"], target=plan["target"],
                                         baseline=controller.outlook[eid]["target"])
                plan.update(status="actif", cause="anticipation")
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
        self.targets = {eid:v["target"] for eid,v in next_active.items() if "pause_cause" not in v}
        self.events = log[-100:]
        if active != next_active or self.events != state.get("events", []):
            controller.store(morning_replay=dict(active=next_active, events=self.events))
