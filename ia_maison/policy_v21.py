"""Pure comfort arbitration. Hardware permissions stay in the coordinator."""
from math import ceil
from statistics import median

import circuit_c
from heating_observations import room_label

FILTER_S = 300
CONFIRM_S = 600

PRIORITY = {"climate.cuisine_2", "climate.sejour"}
SECONDARY = {"climate.buanderie", "climate.chambre_invite", "climate.chambre_monique"}


def delay(zone):
    slope = zone.get("slope_30m")
    if slope is None:
        return 30
    return 15 if slope <= 0 and zone["gap"] >= .5 else 35 if slope > .1 else 25


def demand_target(rooms, persistence=0., weather=0.):
    """Continuous demand index in degrees. Never pass this value to an actuator."""
    gaps = sorted((max(0., room["gap"]) for room in rooms.values()), reverse=True)[:3]
    if not gaps:
        return None, 0
    count = sum(room["gap"] > .15 or (room["action"] == "heating" and room["gap"] > -.2)
                for room in rooms.values())
    deficit = min(2., (gaps[0] + sum(gaps)/len(gaps)) / 2)
    return 20.5 + 1.5*deficit + .25*min(8, count) + .8*persistence + weather, count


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
    demanding = 0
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
        if sum(r["gap"] >= .3 and r["action"] == "heating" for r in sample.values()) >= 2:
            demanding += dt
        else:
            demanding = 0
        score, _ = demand_target(sample, min(1., demanding/7200), bias)
        window = [(t, v) for t, v in window if t >= observed-FILTER_S]
        window.append((observed, score))
        if observed < FILTER_S:
            continue
        value = median(v for _, v in window)
        delta = .5 if value >= current+.25 else -.5 if value <= current-.25 else 0
        if not delta or last != delta:
            since = observed if delta else None
        last = delta
    raw, score, count = direction(rooms, current, weather, min(1., demanding/7200))
    confirmed = observed-since if since is not None and last == raw else 0
    remaining = max(0, FILTER_S-observed) + max(0, CONFIRM_S-confirmed)
    return raw, score, count, remaining


def choose(rooms, zones, local, current, history, start, gaps, weather, forecasts):
    votes, margins, risks = [], [], []
    for eid, room in rooms.items():
        gap = room["gap"]
        slope = zones.get(eid, {}).get("slope_30m") or 0
        remaining = gap - min(.3, max(0, slope))
        if room["vote"] and room["action"] == "heating" and gap >= .3 and remaining >= .25:
            votes.append(eid)
        if gap >= .2 or gap - min(0, slope) >= .25:
            risks.append(eid)
        if eid in PRIORITY:
            margins.append(-gap + min(0, slope))
    raw, score, count, wait = trend(history, start, gaps, rooms, current, weather, forecasts)
    info = dict(demand_index_c=round(score, 2), demand_count=count, votes=votes)
    delta, why = 0, "demande_c_stable"
    urgent = False
    if len(votes) >= 2 and any(e not in SECONDARY for e in votes):
        urgent = any(rooms[e]["gap"] >= 1.2 for e in votes)
        if any(r["gap"] < -.5 and r["action"] != "idle" for r in rooms.values()):
            why = "surchauffe_en_demande"
        elif urgent or raw > 0:
            delta, why = .5, "deficit_collectif_confirme"
        elif local:
            why = "correction_locale_prioritaire"
    elif local:
        why = "correction_locale_prioritaire"
    elif risks:
        why = "confort_fragile"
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
        alternative = "Une correction dans une seule pièce ne couvrirait pas le besoin collectif."
    else:
        detail = " · ".join(reading(e, rooms) for e in sorted(PRIORITY) if e in rooms)
        if info["reason"] == "confort_fragile":
            detail = reading(max(rooms, key=lambda e: rooms[e]["gap"]), rooms)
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
