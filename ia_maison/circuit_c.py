"""Policy and measurements for multi-cycle circuit C trials."""
from dataclasses import dataclass
import math
from statistics import median

import circuit_energy_pairs

DAY = "number.zone_c_temp_day"
NIGHT = "number.zone_c_temp_night"
REGISTERS = {"day": DAY, "night": NIGHT}
PROBE_SECONDS = 90 * 60
MAX_TRIAL_SECONDS = 3 * 3600
ENERGY_WINDOW_SECONDS = 6 * 3600
MIN_CYCLES = 3
MIN_ROOMS = 5
COMFORT_WINDOW = 15 * 60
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
    """Require heating-only boiler hydraulics. The separate electric tank is irrelevant."""
    return [
        cycle for cycle in cycles
        if start <= cycle["start"] < cycle["next_start"] <= end
        and cycle["context"] == "heating_only"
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


def external_sources(rooms):
    return {eid: room["comfort_source"] for eid, room in rooms.items() if room.get("comfort_source")}


def context(water, goals, config, *, rooms=None):
    result = {
        "outside": water["outside"], "goals": goals,
        "regime": water["regime"], "sun": water["sun"],
        "hydraulic": list(water["pump_settings"]), "policy": list(water["signature"]),
        "limits": [water["circuit_limit"], water["boiler_limit"], config.minimum, config.maximum],
    }
    sources = external_sources(rooms or {})
    if sources:
        result["comfort_sources"] = sources
    return result


def comparable(saved, current):
    if not isinstance(saved, dict) or type(saved.get("outside")) not in (int, float):
        return False
    return (saved.get("comfort_sources", {}) == current.get("comfort_sources", {})
            and abs(saved["outside"]-current["outside"]) <= 2
            and all(saved.get(key) == value for key, value in current.items() if key != "outside"))


def energy_verdict(before, after):
    lhs, rhs = before["fioul_estime_l_h"], after["fioul_estime_l_h"]
    if min(before["cycles"], after["cycles"]) < MIN_CYCLES or lhs is None or rhs is None:
        return "provisoire"
    if (rhs > lhs + .05 or (after["marche_mediane_s"] <= 240
                           and after["marche_mediane_s"] < before["marche_mediane_s"] - 30)):
        return "defavorable"
    return "baisse_estimee" if rhs < lhs - .05 else "gain_non_etabli"


def comparison_metrics(before, reference, cycles, context):
    if context.get("comfort_sources"):
        lhs, rhs = circuit_energy_pairs.paired_cycles(reference or [], cycles, context)
        return metrics(lhs), metrics(rhs)
    return before, metrics(cycles)


def headroom(water):
    circuit = water["circuit_limit"] - max(water["target"], water["supply"])
    boiler = water["boiler_limit"] - water["boiler_target"]
    return min(circuit, boiler)


def blocks_raise(room, limit):
    # Only an offline room assessment can supply this extra evidence.
    # Never replace the measured gap used by comfort, learning or reductions.
    if "stable_idle_surplus" in room:
        return room["stable_idle_surplus"] is not True
    return room["gap"] < -limit


def hot_room(order, rooms):
    for eid, room in rooms.items():
        if not blocks_raise(room, .5):
            continue
        if (order.get("v21") and room.get("action")=="idle"
                and eid in order["gaps"] and room["gap"] >= order["gaps"][eid]-.1):
            continue
        return eid
    return None


def overheated(order, rooms):
    return hot_room(order,rooms) is not None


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


def independent_room_reports(rooms, snapshots, now):
    """Count reports for each source itself, not changes to an aggregate timestamp."""
    if not rooms:
        return False
    for eid, room in rooms.items():
        reports=room.get("reports",{})
        if not room["vote"] or not reports:
            return False
        for source,current in reports.items():
            previous = {sample[eid]["reports"].get(source) for sample in snapshots
                        if eid in sample and sample[eid].get("comfort_source") == room.get("comfort_source")
                        and sample[eid].get("reports")}
            if (current is None or not 0<=now-current<=COMFORT_WINDOW
                or not any(t is not None and now-COMFORT_WINDOW<=t<current for t in previous)):
                return False
    return True


def stable_at_target(rooms, snapshots, now):
    if not independent_room_reports(rooms,snapshots,now) or not snapshots:
        return False
    for eid,room in rooms.items():
        gaps=[sample[eid]["gap"] for sample in snapshots if eid in sample
              and sample[eid].get("comfort_source") == room.get("comfort_source")]
        if (not gaps or max(gaps)>0 or room["gap"]>0
            or room["gap"]-min(gaps)>.100001):
            return False
    return True


@dataclass
class ComfortSource:
    """Independent, post-command reports from one source during a trial."""
    command_at: float
    latest: float | None = None
    previous: float | None = None
    gap: float | None = None
    deficit_since: float | None = None
    coherent: bool = False

    def observe(self, reported, gap, now, started):
        if (reported is None or not self.command_at < reported <= now or
            (self.latest is not None and (reported < self.latest or
             (reported == self.latest and gap != self.gap)))):
            self.coherent = False
            self.deficit_since = None
            return
        if reported == self.latest:
            return

        # A conflicting or reordered report stays unresolved until the clock
        # of this source advances beyond its last accepted observation.
        if self.coherent:
            self.previous = self.latest
        if self.latest is None or reported - self.latest > COMFORT_WINDOW:
            self.deficit_since = None
        self.latest, self.gap, self.coherent = reported, gap, True
        if gap is None or gap < .20 or reported < started:
            self.deficit_since = None
        elif self.deficit_since is None:
            self.deficit_since = reported

    def recent_pair(self, now):
        return self.coherent and self.previous is not None and now - self.previous <= COMFORT_WINDOW


class Trial:
    def __init__(self, now, order, water, rooms, baseline_cycles, *, command_at):
        self.started = self.last = now
        self.order = order
        self.water = water
        self.before_cycles = metrics(baseline_cycles)
        self.reports = {eid: set() for eid in rooms}
        self.room_deficits = dict.fromkeys(rooms, 0.)
        self.last_water_read = water["stamp"]
        self.water_samples = []
        # The pre-command context selects the thermal source. A source lost
        # during acknowledgement cannot turn into an ordinary thermostat.
        self.external = order.get("context", {}).get("comfort_sources", {})
        self.reference_pairs = circuit_energy_pairs.pack_reference(baseline_cycles) if self.external else None
        self.last_external = {}
        self.confirmed_sources = self.check_external(rooms, now)
        # A later warm report cannot erase a real deficit seen at acknowledgement.
        self.confirmation_deficit = None
        if self.confirmed_sources and order["want"] < order["before"]:
            for eid in self.external:
                room = rooms[eid]
                if room["gap"] > .30:
                    self.confirmation_deficit = ("deficit_present_avant_confirmation"
                                                 if room["reported"] < now else "confort_degrade")
        self.comfort_sources = {}
        for eid, room in rooms.items():
            if not room["vote"] or (order["want"] >= order["before"] and eid not in self.external):
                continue
            sources = {entity: ComfortSource(command_at) for entity in room["reports"]}
            for entity, source in sources.items():
                source.observe(room["reports"][entity], room["thermal_gaps"].get(entity), now, now)
            self.comfort_sources[eid] = sources

    def check_external(self, rooms, now):
        if self.external != external_sources(rooms):
            return False
        for eid, source in self.external.items():
            room = rooms[eid]
            reports = room.get("reports", {})
            gaps = room.get("thermal_gaps", {})
            if (not room["vote"] or (source == eid and room.get("comfort_source_is_native") is not True)
                or reports.keys() != {eid, source}
                or gaps.keys() != {source} or gaps[source] != room["gap"]
                or room["reported"] != reports[source]
                or any(type(t) not in (float,int) or not 0 <= now-t <= COMFORT_WINDOW for t in reports.values())):
                return False
            previous = self.last_external.get(eid)
            if previous:
                stamps, gap = previous
                if (any(not 0 <= t-stamps[k] <= COMFORT_WINDOW for k,t in reports.items())
                    or reports[source] == stamps[source] and room["gap"] != gap):
                    return False
            self.last_external[eid] = (dict(reports), room["gap"])
        return True

    def observe(self, now, water, rooms, cycles, max_gap, *, at_deadline=False):
        order = self.order
        if not self.confirmed_sources or not self.check_external(rooms, now):
            return "mesure_confort_non_confirmee", None
        if (not 0 < now-self.last <= max_gap or water["regime"] != self.water["regime"]
            or abs(water["outside"]-self.water["outside"]) > 2
            or water["sun"] != self.water["sun"] or water["pump_settings"] != self.water["pump_settings"]
            or water["signature"] != self.water["signature"]
            or any(water[key]!=self.water[key] for key in ("circuit_limit","boiler_limit"))
            or {eid: room["target"] for eid, room in rooms.items()} != order["goals"]):
            return "contexte_modifie", None
        reduction = order["want"] < order["before"]
        if reduction:
            # Confirmation and observation must cover the same rooms and sources.
            if rooms.keys() != self.comfort_sources.keys() or any(
                not room["vote"] or room["reports"].keys() != self.comfort_sources[eid].keys()
                for eid, room in rooms.items()
            ):
                return "mesure_confort_non_confirmee", None
        elif any(not rooms[eid]["vote"] for eid in order["votes"]):
            return "mesure_confort_non_confirmee", None
        if self.confirmation_deficit:
            return self.confirmation_deficit, None
        for eid, room in rooms.items():
            if eid in self.comfort_sources:
                sources = self.comfort_sources[eid]
                for entity, source in sources.items():
                    source.observe(room["reports"].get(entity), room["thermal_gaps"].get(entity),
                                   now, self.started)
                    if not reduction or not source.coherent or source.gap is None:
                        continue
                    if source.gap > .30:
                        if source.latest < self.started:
                            return "deficit_present_avant_confirmation", None
                        return "confort_degrade", None
                    if (order.get("stable_at_target") is True and source.deficit_since is not None
                        and source.latest - source.deficit_since >= 10 * 60):
                        return "confort_degrade", None
                if not all(source.coherent for source in sources.values()):
                    continue
            if room["reported"] >= self.started:
                self.reports[eid].add(room["reported"])
            self.room_deficits[eid] += max(0., room["gap"]) * (now-self.last) / 3600
        self.last = now
        if water["stamp"] > self.last_water_read:
            self.last_water_read = water["stamp"]
            if (abs(water["outside"]-order["outside_before"])<=.5
                and abs(water["target"]-water["supply"])<=FOLLOW_ERROR):
                self.water_samples.append((water["target"],water["supply"]))
        if not reduction and (headroom(water) < WATER_RESERVE or water["boiler_temp"]>=water["boiler_limit"]
                              or overheated(order, rooms)):
            if order.get("v21"):
                if headroom(water) < WATER_RESERVE:
                    return "reserve_eau_insuffisante", None
                if water["boiler_temp"]>=water["boiler_limit"]:
                    return "limite_chaudiere_atteinte", None
                return "surchauffe_piece", None
            return "marge_eau_ou_surchauffe", None
        observed = compared_cycles(cycles, self.started, now, self.water["outside"])
        if (now-self.started < PROBE_SECONDS
            or len(self.water_samples) < 3 or any(len(reports) < 3 for reports in self.reports.values())):
            return None, None
        if self.comfort_sources:
            sources = [source for room_sources in self.comfort_sources.values()
                       for source in room_sources.values()]
            unconfirmed = any(not source.recent_pair(now) for source in sources)
            cooling = reduction and order.get("stable_at_target") is True and any(
                source.deficit_since is not None for source in sources)
            if unconfirmed or cooling:
                return ("confort_non_confirme_fin_essai", None) if at_deadline else (None,None)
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
        before_cycles, after_cycles = comparison_metrics(
            self.before_cycles, self.reference_pairs, observed, order["context"])
        energy = energy_verdict(before_cycles, after_cycles)
        # Missing pre-command cycles cannot be recovered by waiting after dispatch.
        if order.get("v21") and energy == "provisoire" and len(self.reference_pairs or []) < MIN_CYCLES:
            energy = "non_concluant"
        # Once the thermal response has been verified, energy-only follow-up
        # can run passively. An isolated override or missing solar context
        # makes attribution inconclusive, never evidence of a fuel saving.
        inconclusive = "reference_avant_insuffisante"
        if order.get("v23") and (order.get("isolated_rooms") or water["sun"]=="inconnu"):
            inconclusive = "correction_locale_isolee" if order.get("isolated_rooms") else "ensoleillement_inconnu"
            if energy != "defavorable":
                energy = "non_concluant"
        if energy == "provisoire" and not at_deadline and not (order.get("v23") and self.external):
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
            **({"comparison_complete":True, "comparison_ended_at":now,
                "comparison_reason":inconclusive} if energy=="non_concluant" else {}),
            "water_step": water_step,
            "supply_step": supply_step,
            "confort_deficit_degres_heures": {eid: round(gap, 3) for eid, gap in self.room_deficits.items()},
            **({"energy_reference": self.reference_pairs} if self.external and energy == "provisoire" else {}),
            "cycles_avant": before_cycles,
            "cycles_apres": after_cycles,
        }
