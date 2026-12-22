"""Pure comfort arbitration. Hardware permissions stay in the coordinator."""
from math import ceil
from statistics import median

import circuit_c
from heating_observations import room_label

FILTER_S = 300
CONFIRM_S = 600
PERSISTENCE_S = 2 * 3600

PRIORITY = {"climate.cuisine_2", "climate.sejour"}
SECONDARY = {"climate.buanderie", "climate.chambre_invite", "climate.chambre_monique"}


def delay(zone):
    slope = zone.get("slope_30m")
    if slope is None:
        return 30
    return 15 if slope <= 0 and zone["gap"] >= .5 else 35 if slope > .1 else 25


def demand_target(rooms, persistence=0., weather=0.):
    """Continuous demand index in degrees. Never pass this value to an actuator."""
    estimates = [(r.get("forecast_gap", r["gap"]), r) for r in rooms.values()]
    gaps = sorted((max(0., gap) for gap, _ in estimates), reverse=True)[:3]
    if not gaps:
        return None, 0
    count = sum(gap > .15 or (not room.get("local_override") and room["action"] == "heating" and gap >= room["gap"] and gap > -.2)
                for gap, room in estimates)
    deficit = min(2., (gaps[0] + sum(gaps)/len(gaps)) / 2)
    return 20.5 + 1.5*deficit + .25*min(8, count) + .8*persistence + weather, count


def persistence_index(rooms, seconds):
    """0.4.13 catch-up term, based only on measured deficits."""
    ranked = sorted(((r["gap"], seconds.get(e, 0.)) for e, r in rooms.items()
                     if r["gap"] >= .25), reverse=True)[:3]
    return sum(t for _, t in ranked) / (len(ranked) * PERSISTENCE_S) if ranked else 0.


def direction(rooms, current, weather, persistence):
    index, count = demand_target(rooms, persistence, weather)
    if index is None:
        return 0, index, count
    return (.5 if index >= current+.25 else -.5 if index <= current-.25 else 0), index, count


def trend(history, start, gaps, rooms, current, weather, forecasts):
    """Median over five observed minutes, then ten observed minutes on one side.

    Unknown intervals advance neither clock. Re-reading the current state may
    cancel an order, but cannot supply another sample or advance the clock.
    """
    observed = 0
    previous = None
    previous_rooms = {}
    seconds = {}
    window = []
    since = None
    last = 0
    for at, _, _, sample, _, _, _ in history:
        bias = forecasts.get(at, 0.)
        if at < start:
            continue
        dt = max(0, at-previous-gaps.get(at, 0)) if previous is not None else 0
        previous = at
        observed += dt
        # A first cold reading cannot establish a deficit in the preceding
        # interval. Integrate the previous sample and never credit a gap.
        if dt:
            for eid, room in previous_rooms.items():
                gap = room["gap"]
                rate = 1 if gap >= .25 else -2 if gap <= .10 else -.5
                seconds[eid] = min(PERSISTENCE_S, max(0., seconds.get(eid, 0.) + rate * dt))
        previous_rooms = sample
        score, _ = demand_target(sample, persistence_index(sample, seconds), bias)
        window = [(t, v) for t, v in window if t >= observed-FILTER_S]
        window.append((observed, score))
        if observed < FILTER_S:
            continue
        value = median(v for _, v in window)
        delta = .5 if value >= current+.25 else -.5 if value <= current-.25 else 0
        if not delta or last != delta:
            since = observed if delta else None
        last = delta
    raw, score, count = direction(rooms, current, weather, persistence_index(rooms, seconds))
    confirmed = observed-since if since is not None and last == raw else 0
    remaining = max(0, FILTER_S-observed) + max(0, CONFIRM_S-confirmed)
    return raw, score, count, remaining


def collective_recovery(rooms, candidates, history, start, gaps, minimum):
    """Same cold rooms throughout the usable window, including a living area.

    A poll can sustain a condition but it cannot count as a renewed report.
    Before the deadline reserve the collective correction. At the deadline
    release it if the evidence is insufficient, so local control can resume.
    """
    remaining = FILTER_S + CONFIRM_S
    later = None
    eligible = [e for e in candidates if e not in SECONDARY and rooms[e]["gap"] >= minimum]
    for at, _, _, sample, _, _, _ in reversed(history):
        if at < start:
            break
        earlier = [e for e in eligible if e in sample and sample[e]["vote"] and not sample[e].get("local_override")
                   and sample[e]["action"] == "heating" and sample[e]["gap"] >= minimum]
        if len(earlier) < 2 or not PRIORITY.intersection(earlier):
            break
        eligible = earlier
        if later is not None:
            remaining -= max(0, later-at-gaps.get(later, 0))
        later = at
        if remaining <= 0:
            eligible = [e for e in eligible if sample[e].get("reported") is not None
                        and rooms[e]["reported"] > sample[e]["reported"]
                        and rooms[e]["gap"] >= sample[e]["gap"]]
            break
    if len(eligible) < 2 or not PRIORITY.intersection(eligible):
        return [], 0
    return eligible, max(0, remaining)


def choose(rooms, zones, local, current, history, start, gaps, weather, forecasts):
    votes, margins, risks = [], [], []
    cold, preheat = [], []
    for eid, room in rooms.items():
        gap = room["gap"]
        slope = zones.get(eid, {}).get("slope_30m") or 0
        remaining = gap - min(.3, max(0, slope))
        if room["vote"] and not room.get("local_override") and room["action"] == "heating" and gap >= .3 and remaining >= .25:
            votes.append(eid)
        projected = room.get("forecast_gap", gap)
        if (room["vote"] and not room.get("local_override") and room["action"] == "heating" and gap >= .2 and slope <= 0 and projected >= gap
                and room.get("reported") is not None):
            cold.append(eid)
        if projected >= .2 and projected > gap:
            preheat.append(eid)
        if gap >= .2 or gap - min(0, slope) >= .25:
            risks.append(eid)
        if eid in PRIORITY:
            margins.append(-gap + min(0, slope))
    raw, score, count, wait = trend(history, start, gaps, rooms, current, weather, forecasts)
    info = dict(demand_index_c=round(score, 2), demand_count=count, votes=votes)
    delta, why = 0, "demande_c_stable"
    strong = len(votes) >= 2 and any(e not in SECONDARY for e in votes)
    urgent = strong and any(rooms[e]["gap"] >= 1.2 for e in votes)
    if not urgent and not (strong and raw > 0) and len(cold) >= 2 and PRIORITY.intersection(cold):
        # A low index alone must not strand two persistently cold rooms. A
        # smaller shortfall may support a rise only if the index also calls for it.
        recovery, left = collective_recovery(rooms, cold, history, start, gaps,
                                              .2 if raw > 0 else .3)
        if recovery:
            info.update(votes=recovery, collective_recovery=True)
            wait = max(wait, left) if raw > 0 else left
    if (strong and (urgent or raw > 0)) or info.get("collective_recovery"):
        if any(r["gap"] < -.5 and r["action"] != "idle" for r in rooms.values()):
            why = "surchauffe_en_demande"
        else:
            delta, why = .5, "deficit_collectif_confirme"
    elif local:
        why = "correction_locale_prioritaire"
    elif risks:
        why = "confort_fragile"
    elif preheat:
        info["preheat"] = preheat
    elif len(margins) != len(PRIORITY) or min(margins) < 0 or sum(margins) < .3:
        why = "marge_pieces_de_vie_insuffisante"
    elif raw < 0:
        delta, why = -.5, "marge_confort"
    if delta and wait and not urgent:
        info.update(trend_remaining_s=ceil(wait), reason="confirmation_tendance_c")
    else:
        info["reason"] = why
    info["proposed_delta"] = delta
    return info


def degrees(value):
    return f"{value:.1f}".replace(".", ",") + " °C"


def name(eid):
    # Stable numbering even when an optional room is absent.
    index = {"climate.chambre_adaline": 7, "climate.chambre_octave": 8,
             "climate.chambre_monique": 10}.get(eid, 1)
    return room_label(eid, index)


def reading(eid, rooms):
    room = rooms[eid]
    return f'{name(eid)} {degrees(room["target"]-room["gap"])} pour {degrees(room["target"])}'


def local_note(eid, zone, target):
    return (f'{name(eid)} à {degrees(zone["t"])} pour {degrees(zone["target"])}. '
            f'Demande de chauffe. Correction temporaire à {degrees(target)}.')


def explain(rooms, info, current):
    delta, votes = info["proposed_delta"], info["votes"]
    if delta > 0:
        cold = sorted(votes, key=lambda e: rooms[e]["gap"], reverse=True)
        detail = f"{len(votes)} pièces en demande et sous leur cible. " + " · ".join(reading(e, rooms) for e in cold[:2])
        if info.get("collective_recovery") and not info.get("trend_remaining_s"):
            detail += ". Déficit persistant depuis au moins 15 minutes sans remontée."
        alternative = "Une correction dans une seule pièce ne couvrirait pas le besoin collectif."
    else:
        detail = " · ".join(reading(e, rooms) for e in sorted(PRIORITY) if e in rooms)
        if info["reason"] == "confort_fragile":
            detail = reading(max(rooms, key=lambda e: rooms[e]["gap"]), rooms)
        if info.get("preheat"):
            detail = "Baisse différée avant le prochain créneau de confort. " + " · ".join(
                reading(e, rooms) for e in info["preheat"][:2])
        alternative = ("Pas de correction locale à engager." if delta < 0 else
                       "Le circuit reste à " + degrees(current) + ".")
    if info.get("trend_remaining_s"):
        detail += f'. Encore {ceil(info["trend_remaining_s"]/60)} min de tendance à confirmer.'
    elif delta:
        detail += f". Palier de {degrees(current+delta)}."
    return detail, alternative


def return_note(reason, rooms, order, proof, hydraulic):
    if reason == "surchauffe_piece":
        eid = circuit_c.hot_room(order, rooms)
        if eid:
            return f'{reading(eid, rooms)}. Avant la hausse, {degrees(rooms[eid]["target"]-order["gaps"][eid])}.'
    if reason in ("confort_degrade", "deficit_present_avant_confirmation",
                  "palier_conserve_confort_degrade", "palier_conserve_confort_autre_piece_degrade") and rooms:
        return reading(max(rooms, key=lambda e: rooms[e]["gap"]), rooms) + ". Confort insuffisant."
    if reason in ("reserve_eau_insuffisante", "limite_chaudiere_atteinte", "depart_c_ne_suit_pas_sa_consigne"):
        labels = (("zone_c_departure_temp", "Départ"), ("zone_c_target_temp", "cible"),
                  ("zone_c_max_departure", "limite C"), ("boiler_temp", "chaudière"),
                  ("boiler_target_temp", "cible chaudière"), ("boiler_max_temp", "limite chaudière"))
        values = [f"{label} {degrees(proof[key])}" for key, label in labels if type(proof.get(key)) in (int,float)]
        if values:
            return " · ".join(values)
    if reason in ("preuve_debit_wilo_non_confirmee","circulation_non_confirmee") and hydraulic.get("flow") is not None:
        return f'Débit Wilo {hydraulic["flow"]} m³/h. Circulation non confirmée.'
    return {
        "contexte_modifie": "Les conditions ont changé pendant l’essai.",
        "mesure_confort_non_confirmee": "Les relevés ne permettent plus de vérifier le confort.",
        "amelioration_collective_non_confirmee": "L’amélioration collective attendue reste à démontrer.",
        "effet_eau_non_confirme": "La variation attendue de la température d’eau reste à démontrer.",
        "energie_defavorable": "La comparaison énergétique est défavorable au nouveau palier.",
        "compteur_wilo_non_actualise": "Le compteur Wilo n’a pas avancé depuis plus de quatre minutes.",
        "couverture_des_pieces_modifiee": "Les pièces suivies ont changé depuis le début de l’essai.",
    }.get(reason, (reason or "essai non concluant").replace("_", " ").capitalize() + ".")


def outcome_note(result, order, rooms):
    if order["want"] < order["before"]:
        comfort = f'Confort vérifié dans {len(rooms)} pièces.'
    else:
        gain = median(order["gaps"][e]-rooms[e]["gap"] for e in order["votes"])
        comfort = f'Réchauffement médian des pièces en demande de {degrees(gain)}.'
    energy = {"non_concluant":"Bilan énergétique non concluant.",
              "provisoire":"Bilan énergétique en cours.",
              "baisse_estimee":"Baisse de consommation estimée.",
              "defavorable":"Bilan énergétique défavorable."}.get(result["energy"], "Gain énergétique non établi.")
    return f'{comfort} Variation du départ d’eau de {degrees(result["supply_step"])}. {energy}'
