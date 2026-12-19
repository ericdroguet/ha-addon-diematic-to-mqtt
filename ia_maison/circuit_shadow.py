"""Offline-only comparison for the day C 23 -> 22.5 hypothesis."""
from collections import deque
from copy import copy
import circuit_c

class Reference:
    def __init__(self, cadence=60, max_break=360):
        self.samples = deque(maxlen=400)
        self.cadence = cadence
        self.max_break = max_break
        self.hole = None
        self.interrupted = False

    def reset(self):
        self.samples.clear()
        self.hole = None
        self.interrupted = False

    def add(self, sample):
        now, key, outside = sample[:3]
        if self.samples:
            last = self.samples[-1]
            dt = now - last[0]
            if (not 0 < dt <= self.max_break or key != last[1]
                    or abs(outside - self.samples[0][2]) > 2):
                self.reset()
            elif self.interrupted or dt > self.cadence * 1.5:
                if self.hole:
                    self.reset()
                else:
                    self.hole = (last[0], now)
        self.interrupted = False
        self.samples.append(sample)
        if self.hole and self.samples[0][0] >= self.hole[1]:
            self.hole = None

    def compare(self, controller, rows, before, now):
        def hold(reason):
            return dict(reason=reason, candidate=None)
        history = controller.circuit_history
        if (controller.stop_c or controller.wilo_hydraulic_pending
                or controller.data.get("phase") != "idle"
                or before.get("order") or before.get("reason") == "boosts_locaux_suspendus"):
            self.reset()
            return hold("priorite_ou_action_en_cours")
        if controller.flow_ready is None or not history or history[-1][0] != now:
            self.interrupted = True
            return hold("mesure_actuelle_absente")
        sample = history[-1]
        if sample[1][0] != 23 or sample[1][-1]:
            self.reset()
            return hold("consigne_ou_couverture")
        self.add(sample)
        start = max(self.samples[0][0], controller.data.get("last_completed", 0))
        unknown = 0
        cycles = controller.circuit_cycles
        if self.hole:
            left, right = self.hole
            unknown = max(0, right - max(left, start))
            cycles = [c for c in cycles if c["next_start"] <= left or c["start"] >= right]
            if now - right < 900:
                return hold("quinze_minutes_fraiches_requises")
        observed = now - start - unknown
        if observed < 2700:
            return dict(hold("reference_incomplete"), observed_s=observed, unknown_s=unknown)
        saved = controller.data.get("circuit_c", {}).get("day", {})
        if (saved.get("validated") or {}).get("energy") == "non_concluant":
            self.reset()
            return hold("nouvelle_reference_requise")
        if len(circuit_c.compared_cycles(cycles, start, now, sample[2])) < circuit_c.MIN_CYCLES:
            return hold("cycles_complets_insuffisants")
        probe = copy(controller)
        probe.backend = None
        probe.circuit_history = self.samples.copy()
        probe.circuit_cycles = cycles
        report = dict(before)
        type(probe).plan_circuit(probe, rows, report, now, record=False)
        order = report.get("order") or {}
        candidate = (order.get("regime") == "day" and order.get("before") == 23
                     and order.get("want") == 22.5 and not order.get("energy_return"))
        return dict(reason=report["adaptive_circuit"]["reason"], observed_s=observed,
                    unknown_s=unknown, candidate=22.5 if candidate else None)
