"""Offline-only comparison for the day C 23 -> 22.5 hypothesis."""
from collections import deque
from copy import copy
import math
import circuit_c
from house_control import Coordinator, RETRY_AFTER_POOR_S
from circuit_energy_pairs import reference_in_context

class Reference:
    def __init__(self, cadence=60, max_break=360, *, memory=None):
        self.memory = memory
        self.samples = deque(maxlen=400)
        self.cadence = cadence
        self.max_break = max_break
        self.holes = deque()
        self.interrupted = False
        self.icon_wait = None

    def reset(self):
        self.samples.clear()
        self.holes.clear()
        self.interrupted = False
        self.icon_wait = None

    def wait_for_icon_pair(self, now, first_report):
        # A first fresh reading ends the outage but cannot qualify the Icon
        # pair. Keep the entire requalification interval out of the evidence.
        if not self.samples or not self.interrupted:
            return False
        if self.icon_wait is None:
            if not 0 < now-self.samples[-1][0] <= self.max_break:
                return False
        else:
            first, last = self.icon_wait
            if (first != first_report or not 0 < now-last <= self.cadence*1.5
                    or now-first > circuit_c.COMFORT_WINDOW):
                return False
        self.icon_wait = (first_report, now)
        return True

    def add(self, sample):
        now, key, outside = sample[:3]
        if self.samples:
            last = self.samples[-1]
            dt = now - last[0]
            pair = (self.icon_wait is not None
                    and 0 < now-self.icon_wait[1] <= self.cadence*1.5
                    and 0 < now-self.icon_wait[0] <= circuit_c.COMFORT_WINDOW)
            if (not (0 < dt <= self.max_break or pair) or key != last[1]
                    or abs(outside - self.samples[0][2]) > 2):
                self.reset()
            elif self.interrupted or dt > self.cadence * 1.5:
                self.holes.append((last[0], now))
                # Retain at most two short gaps. A third retires only the
                # evidence before the oldest recovery, never a partial interval.
                if len(self.holes) > 2:
                    _, cutoff = self.holes.popleft()
                    while self.samples and self.samples[0][0] < cutoff:
                        self.samples.popleft()
        self.interrupted = False
        self.icon_wait = None
        self.samples.append(sample)
        while self.holes and self.samples[0][0] >= self.holes[0][1]:
            self.holes.popleft()

    def compare(self, controller, rows, before, now, *, planner_reason=None, collective=False):
        evidence = {}
        if controller.supervised_trial_locked:
            status = controller.supervised_trial_status()
            permit = controller.data.get("supervised_circuit_trial")
            evidence.update(trial_mode=status["enabled_mode"],
                            trial_state=status["state"] if permit is not None else "absent",
                            trial_expires_at=status.get("arm_expires_at"),
                            trial_permit_fresh=controller.fresh_trial_permit(now))
        saved = controller.data.get("circuit_c", {}).get("day", {})
        previous = saved.get("validated") or {}
        if self.memory is not None:
            self.memory.record(previous, now)

        def hold(reason):
            return dict(evidence, reason=reason, candidate=None)
        history = controller.circuit_history
        if (controller.stop_c or controller.wilo_hydraulic_pending
                or controller.data.get("phase") != "idle"
                or before.get("order") or before.get("reason") == "boosts_locaux_suspendus"):
            self.reset()
            return hold("priorite_ou_action_en_cours")
        if controller.flow_ready is None or not history or history[-1][0] != now:
            if planner_reason and planner_reason not in (
                    "preuve_debit_wilo_non_confirmee", "lecture_diematic_non_confirmee",
                    "distribution_circuit_c_non_confirmee"):
                self.reset()
                return hold(planner_reason)
            self.interrupted = True
            if self.samples:
                evidence["unknown_s"] = max(0, now - self.samples[-1][0])
            return hold("mesure_actuelle_absente")
        sample = history[-1]
        if sample[1][0] != 23 or sample[1][-1]:
            self.reset()
            return hold("consigne_ou_couverture")
        self.add(sample)
        context = dict(sample[1][3], outside=sample[2])
        start = max(self.samples[0][0], controller.data.get("last_completed", 0))
        comparable = (previous.get("value") in (23, 22.5)
                      and circuit_c.comparable(previous.get("context"), context))
        # The coordinator's own baseline at 23 and its vetoes remain authoritative.
        current_boundary = previous.get("value") == 23 and previous.get("energy") == "non_concluant"
        recalled = self.memory.recall(context, now) if self.memory is not None else None
        if recalled and not current_boundary:
            recent = previous.get("comparison_ended_at", previous.get("at"))
            if not comparable or (type(recent) in (float, int)
                                  and recalled["comparison_ended_at"] >= recent):
                previous = recalled
                comparable = True
                evidence["previous_at"] = recalled["comparison_ended_at"]
        for failure in reversed(saved.get("failures", [])):
            if failure.get("value") == 22.5 and circuit_c.comparable(failure.get("context"), context):
                evidence["failure_reason"] = failure.get("reason")
                break
        if comparable:
            evidence.update(previous_energy=previous.get("energy"),
                            previous_reason=previous.get("comparison_reason"))
        # A closed comparison sets a fixed boundary, never a recurring veto.
        new_reference = (previous.get("energy") == "non_concluant"
                         and (previous.get("value") == 23 or comparable))
        if new_reference:
            ended = previous.get("comparison_ended_at")
            if type(ended) not in (int, float) or not math.isfinite(ended) or not 0 < ended <= now:
                return hold("fin_comparaison_non_confirmee")
            start = max(start, ended)

        if comparable and previous.get("energy") == "defavorable" and previous.get("value") == 22.5:
            ended = previous.get("comparison_ended_at", previous.get("at"))
            if type(ended) not in (int, float) or not math.isfinite(ended) or not 0 < ended <= now:
                return hold("fin_comparaison_non_confirmee")
            remaining = ended + RETRY_AFTER_POOR_S - now
            if remaining > 0:
                evidence["retry_remaining_s"] = remaining
                if not collective:
                    return hold("energie_defavorable_dans_un_contexte_comparable")

        cycles = controller.circuit_cycles
        unknown = fresh_remaining = 0
        holes = [(left, right) for left, right in self.holes if right > start]
        for left, right in holes:
            # A completed cycle may reveal a change invisible at both endpoints.
            overlap = [c for c in controller.circuit_cycles if c["start"] < right and left < c["next_start"] <= now]
            if any(c.get("context") != "heating_only" or c.get("electric_ecs_context") != "off"
                   or c.get("room_target_changes") != 0 or c.get("wilo_settings_changed") is not False
                   for c in overlap):
                self.reset()
                self.add(sample)
                return hold("changement_pendant_interruption")
            unknown += right - max(left, start)
            cycles = [c for c in cycles if c["next_start"] <= left or c["start"] >= right]
            fresh_remaining = max(0, circuit_c.COMFORT_WINDOW - (now - right))

        observed = max(0, now - start - unknown)
        eligible = circuit_c.compared_cycles(cycles, start, now, sample[2])
        if new_reference and context.get("comfort_sources"):
            eligible = reference_in_context(eligible, context)
        evidence.update(observed_s=observed, unknown_s=unknown, gaps=len(holes), fresh_remaining_s=fresh_remaining,
                        observation_remaining_s=max(0, 2700 - observed),
                        cycles=len(eligible), cycles_required=circuit_c.MIN_CYCLES)
        if fresh_remaining:
            return hold("quinze_minutes_fraiches_requises")
        if observed < 2700:
            return hold("reference_incomplete")
        if len(eligible) < circuit_c.MIN_CYCLES:
            return hold("cycles_complets_insuffisants")
        if new_reference and circuit_c.metrics(eligible)["fioul_estime_l_h"] is None:
            return hold("reference_energetique_insuffisante")
        probe = copy(controller)
        probe.backend = None
        probe.circuit_history = deque(s for s in self.samples if s[0] >= start)
        probe.circuit_cycles = cycles
        report = dict(before)
        Coordinator.plan_circuit(probe, rows, report, now, record=False)
        if probe.supervised_trial_locked:
            evidence["thermal_reason"] = report["adaptive_circuit"]["reason"]
            probe.limit_supervised_trial(report, now)
            if (report.get("reason") == "essai_unique_deja_consomme"
                    and evidence["trial_state"] == "expired"):
                return hold("autorisation_essai_unique_expiree")
        if not probe.enabled:
            return hold("regulation_desactivee")
        order = report.get("order") or {}
        if collective and evidence.get("retry_remaining_s", 0) > 0 and order.get("want") == 22.5:
            return hold("energie_defavorable_dans_un_contexte_comparable")
        candidate = (order.get("regime") == "day" and order.get("before") == 23
                     and order.get("want") == 22.5 and not order.get("energy_return"))
        if (collective and order.get("regime") == "day" and order.get("before") == 23
                and order.get("want") == 23.5 and len(order.get("votes", [])) >= 3
                and not order.get("energy_return")):
            return dict(evidence, reason=report["adaptive_circuit"]["reason"],
                        candidate=23.5, votes=order["votes"])
        return dict(evidence, reason=report["adaptive_circuit"]["reason"],
                    candidate=22.5 if candidate else None)
