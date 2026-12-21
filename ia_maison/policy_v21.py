"""Pure comfort arbitration. Hardware permissions stay in the coordinator."""
PRIORITY = {"climate.cuisine_2", "climate.sejour"}
SECONDARY = {"climate.buanderie", "climate.chambre_invite", "climate.chambre_monique"}


def delay(zone):
    slope = zone.get("slope_30m")
    if slope is None:
        return 30
    return 15 if slope <= 0 and zone["gap"] >= .5 else 35 if slope > .1 else 25


def choose(rooms, zones, local):
    votes, margins, risks = [], [], []
    for eid, room in rooms.items():
        gap = room["gap"]
        slope = zones.get(eid, {}).get("slope_30m") or 0
        # A trend can temper a request, never invent a measured deficit.
        remaining = gap - min(.3, max(0, slope))
        if room["vote"] and room["action"] == "heating" and gap >= .3 and remaining >= .25:
            votes.append(eid)
        if gap >= .2 or gap - min(0, slope) >= .25:
            risks.append(eid)
        if eid in PRIORITY:
            margins.append(-gap + min(0, slope))
    if len(votes) >= 2 and any(e not in SECONDARY for e in votes):
        if any(r["gap"] < -.5 and r["action"] != "idle" for r in rooms.values()):
            return 0, votes, "surchauffe_en_demande"
        return .5, votes, "deficit_collectif_confirme"
    if local:
        return 0, votes, "correction_locale_prioritaire"
    if risks:
        return 0, votes, "confort_fragile"
    if len(margins) == len(PRIORITY) and min(margins) >= 0 and sum(margins) >= .3:
        return -.5, votes, "marge_confort"
    return 0, votes, "marge_pieces_de_vie_insuffisante"
