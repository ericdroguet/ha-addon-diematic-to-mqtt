"""Policy and measurements for multi-cycle circuit C trials."""
from dataclasses import dataclass
import math
from statistics import median

DAY = "number.zone_c_temp_day"
NIGHT = "number.zone_c_temp_night"
REGISTERS = {"day": DAY, "night": NIGHT}
PROBE_SECONDS = 90 * 60
MAX_TRIAL_SECONDS = 3 * 3600
ENERGY_WINDOW_SECONDS = 6 * 3600
MIN_CYCLES = 3
MIN_ROOMS = 5
# Reserve 3 K per exploratory half-degree, plus 2 K of standing headroom.
# The exploratory allowance exceeds the scenario estimate of 1.4 K per step.
WATER_RESERVE = 2.
PROBE_ALLOWANCE = 3.
FOLLOW_ERROR = 4.
MIN_FLOW = 1.3


def setting(value):
    return type(value) in (float, int) and 19 <= value <= 25 and value * 2 % 1 == 0


@dataclass(frozen=True)
class Settings:
    minimum: float = 19.
    maximum: float = 25.
    fallback_day: float = 23.
    fallback_night: float = 23.
    schedule: str = ""

    def __post_init__(self):
        if (not all(setting(v) for v in (self.minimum, self.maximum, self.fallback_day, self.fallback_night))
            or not self.minimum <= min(self.fallback_day, self.fallback_night)
            or not max(self.fallback_day, self.fallback_night) <= self.maximum
            or not self.schedule.startswith("schedule.")):
            raise ValueError("configuration_circuit_c_adaptatif_invalide")

    def fallback(self, regime):
        return self.fallback_day if regime == "day" else self.fallback_night


def compared_cycles(cycles, start, end, outside):
    return [
        cycle for cycle in cycles
        if start <= cycle["start"] < cycle["next_start"] <= end
        and cycle["context"] == "heating_only" and cycle["electric_ecs_context"] == "off"
        and cycle["peak_complete"] and not cycle["wilo_settings_changed"]
        and cycle.get("room_target_changes") == 0
        and cycle["observed_means"].get("outdoor") is not None
        and abs(cycle["observed_means"]["outdoor"]-outside) <= 2
    ]


def metrics(cycles):
    fuel_available = bool(cycles) and all(c["fuel_coverage"] >= .9 for c in cycles)
    return {
        "cycles": len(cycles),
        "marche_mediane_s": median(c["on_s"] for c in cycles) if cycles else None,
        "arret_median_s": median(c["off_s"] for c in cycles) if cycles else None,
        "marches_4min_ou_moins": sum(c["on_s"]<=240 for c in cycles),
        "coupure_mediane_c": median(c["boiler_stop_c"] for c in cycles) if cycles else None,
        "pic_observe_c": max((c["boiler_peak_c"] for c in cycles), default=None),
        "fioul_estime_l_h": (
            round(3600 * sum(c["fuel_l_observed"] for c in cycles)
                  / sum(c["duration_s"] * c["fuel_coverage"] for c in cycles), 3)
            if fuel_available else None
        ),
    }


def context(water, goals, config):
    return {
        "outside": water["outside"], "goals": goals,
        "regime": water["regime"], "sun": water["sun"],
        "hydraulic": list(water["pump_settings"]), "policy": list(water["signature"]),
        "limits": [water["circuit_limit"], water["boiler_limit"], config.minimum, config.maximum],
    }


def comparable(saved, current):
    if not isinstance(saved, dict) or type(saved.get("outside")) not in (int, float):
        return False
    return (abs(saved["outside"]-current["outside"]) <= 2
            and all(saved.get(key) == value for key, value in current.items() if key != "outside"))


def energy_verdict(before, after):
    lhs, rhs = before["fioul_estime_l_h"], after["fioul_estime_l_h"]
    if min(before["cycles"], after["cycles"]) < MIN_CYCLES or lhs is None or rhs is None:
        return "provisoire"
    if (rhs > lhs + .05 or (after["marche_mediane_s"] <= 240
                           and after["marche_mediane_s"] < before["marche_mediane_s"] - 30)):
        return "defavorable"
    return "baisse_estimee" if rhs < lhs - .05 else "gain_non_etabli"


def headroom(water):
    circuit = water["circuit_limit"] - max(water["target"], water["supply"])
    boiler = water["boiler_limit"] - water["boiler_target"]
    return min(circuit, boiler)


def upper_bound(config, water, current, previous):
    observed = (previous or {}).get("water_step")
    allowance = PROBE_ALLOWANCE if observed is None else max(
        PROBE_ALLOWANCE, abs(observed) + 1., abs(previous.get("supply_step", observed)) + 1.)
    steps = max(0, math.floor((headroom(water)-WATER_RESERVE) / allowance))
    upper = min(config.maximum, current + .5 * steps)
    # Beyond the first upward step, require a measured response from the last trial.
    if water["boiler_temp"]>=water["boiler_limit"] or (
        current > config.fallback(water["regime"]) and observed is None
    ):
        return min(current, upper)
    return upper


class Trial:
    def __init__(self, now, order, water, rooms, baseline_cycles):
        self.started = self.last = now
        self.order = order
        self.water = water
        self.before_cycles = metrics(baseline_cycles)
        self.reports = {eid: set() for eid in rooms}
        self.room_deficits = dict.fromkeys(rooms, 0.)
        self.last_water_read = water["stamp"]
        self.water_samples = []

    def observe(self, now, water, rooms, cycles, max_gap, *, at_deadline=False):
        order = self.order
        if (not 0 < now-self.last <= max_gap or water["regime"] != self.water["regime"]
            or abs(water["outside"]-self.water["outside"]) > 2
            or water["sun"] != self.water["sun"] or water["pump_settings"] != self.water["pump_settings"]
            or water["signature"] != self.water["signature"]
            or any(water[key]!=self.water[key] for key in ("circuit_limit","boiler_limit"))
            or {eid: room["target"] for eid, room in rooms.items()} != order["goals"]):
            return "contexte_modifie", None
        reduction = order["want"] < order["before"]
        if (reduction and any(not room["vote"] for room in rooms.values())
            or not reduction and any(not rooms[eid]["vote"] for eid in order["votes"])):
            return "mesure_confort_non_confirmee", None
        for eid, room in rooms.items():
            if room["reported"] >= self.started:
                self.reports[eid].add(room["reported"])
            self.room_deficits[eid] += max(0., room["gap"]) * (now-self.last) / 3600
        self.last = now
        if water["stamp"] > self.last_water_read:
            self.last_water_read = water["stamp"]
            if (abs(water["outside"]-order["outside_before"])<=.5
                and abs(water["target"]-water["supply"])<=FOLLOW_ERROR):
                self.water_samples.append((water["target"],water["supply"]))
        if reduction and any(room["gap"] > .30 for room in rooms.values()):
            return "confort_degrade", None
        if not reduction and (headroom(water) < WATER_RESERVE or water["boiler_temp"]>=water["boiler_limit"]
                              or any(room["gap"] < -.5 for room in rooms.values())):
            return "marge_eau_ou_surchauffe", None
        observed = compared_cycles(cycles, self.started, now, self.water["outside"])
        if (now-self.started < PROBE_SECONDS
            or len(self.water_samples) < 3 or any(len(reports) < 3 for reports in self.reports.values())):
            return None, None
        water_step = round(median(target for target,_ in self.water_samples)-self.water["target"],2)
        supply_step = round(median(supply for _,supply in self.water_samples)-self.water["supply"],2)
        direction = -1 if reduction else 1
        if min(direction*water_step,direction*supply_step)<.3:
            return "effet_eau_non_confirme", None
        if not reduction:
            votes = order["votes"]
            gains = [order["gaps"][eid]-rooms[eid]["gap"] for eid in votes]
            if median(gains) < .20 or any(rooms[eid]["gap"] >= order["gaps"][eid]+.20 for eid in votes):
                return "amelioration_collective_non_confirmee", None
        after_cycles = metrics(observed)
        energy = energy_verdict(self.before_cycles, after_cycles)
        if energy == "provisoire" and not at_deadline:
            return None, None
        if reduction and energy == "defavorable":
            return "energie_defavorable", None
        return "palier_valide", {
            "at": now,
            "value": order["want"],
            "previous_value": order["before"],
            "fallback": order["fallback"],
            "context": order["context"],
            "observation_at": self.started,
            "energy": energy,
            "water_step": water_step,
            "supply_step": supply_step,
            "confort_deficit_degres_heures": {eid: round(gap, 3) for eid, gap in self.room_deficits.items()},
            "cycles_avant": self.before_cycles,
            "cycles_apres": after_cycles,
        }
