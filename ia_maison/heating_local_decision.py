"""Attach the actual Circuit C decision to a passive observation, without issuing commands."""
import re

import circuit_c
from heating_journal import timestamp


# Conditions refer to the actual guard, and never waive the other guards.
RESUME = {
    "deficit_source_ambiante_interdit_la_baisse": "Réévaluer lorsque la température ambiante atteint sa cible.",
    "nouveau_releve_icon_attendu": "Attendre un relevé Icon publié après l’interruption.",
    "variation_icon_a_confirmer": "Variation Icon inhabituelle. Attendre des relevés stables sur six minutes.",
    "deux_rapports_ambiants_attendus": "Attendre deux rapports ambiants indépendants suffisamment espacés.",
    "source_ambiante_indisponible": "Attendre la requalification de la sonde ambiante.",
    "preuve_debit_wilo_non_confirmee": "Attendre la qualification de la preuve de débit Wilo.",
    "reprise_wilo_en_attente": "Attendre la requalification de la circulation après interruption.",
    "attente_reference_confort_eau_et_cycles": "Attendre la fenêtre de référence de confort, d’eau et de cycles.",
    "rapports_independants_des_pieces_insuffisants": "Attendre de nouveaux rapports indépendants dans les pièces.",
    "couverture_des_pieces_incomplete": "Rétablir la couverture des pièces requises.",
    "autre_piece_sous_la_cible": "Réévaluer la baisse lorsque toutes les pièces atteignent leur cible.",
    "repli_circuit_attend_jour_circulation_et_fin_ecs": "Attendre le régime jour, la circulation et la fin de la priorité ECS.",
    "repli_circuit_attend_lecture_et_fin_ecs": "Attendre une lecture valide, la circulation et la fin de la priorité ECS.",
}
LOCAL_PRIORITY = {"correction_locale_prioritaire", "correction_locale_prioritaire_eau_disponible",
                  "repli_energie_differe_correction_locale_prioritaire"}
SESSION_ACTIONS = {"intention_palier_circuit": "propose", "palier_circuit_confirme_modbus": "confirmed",
                   "palier_circuit_conserve": "hold", "repli_circuit_confirme": "restored",
                   "essai_unique_restitution_historique_confirmee": "observe",
                   "essai_unique_arret_operateur_demande": "observe", "essai_unique_arret_operateur_accepte": "observe",
                   "essai_unique_annule_par_arret_operateur": "observe", "essai_unique_arret_operateur_historique": "observe",
                   "essai_unique_arret_operateur_confirme": "restored"}
POSITIVE = {"ok", "confort_stable_a_la_cible", "marge_confort", "deficit_collectif_confirme"}


def _code(raw):
    return raw if isinstance(raw, str) and re.fullmatch(r"[a-z][a-z_0-9]{1,120}", raw) else None


def _setting(value, at):
    if not circuit_c.setting(value):
        return None
    return {"value": value, "unit": "°C", "at": at, "origin": "derived", "confidence": "unknown"}


def _is_circuit(mark):
    return isinstance(mark, dict) and mark.get("zone") in circuit_c.REGISTERS.values()


def _is_candidate(order):
    return isinstance(order, dict) and order.get("adaptive_c") is True


def _receipt(mark, history, sent_at, returning):
    if sent_at is None or sent_at > timestamp(mark["at"]):
        return None
    for previous in reversed(history):
        if (not _is_circuit(previous) or timestamp(previous.get("at")) != sent_at
            or previous.get("zone") != mark.get("zone")
            or (previous.get("before"), previous.get("want")) != (mark.get("before"), mark.get("want"))):
            continue
        reason = _code(previous.get("event"))
        if reason is None or reason in SESSION_ACTIONS and reason != "intention_palier_circuit":
            continue
        if returning == (reason == "intention_palier_circuit"):
            continue
        before, target = mark.get("before"), mark.get("want")
        if circuit_c.setting(before) and circuit_c.setting(target):
            return {"status": "confirmed", "kind": "return" if returning else "step", "command_at": sent_at,
                    "before_c": target if returning else before, "target_c": before if returning else target}
    return None


def enrich(event, report, data, *, enabled, adaptive_enabled):
    """A registry transition must belong to this step, even immediately after a restart."""
    captured = timestamp(event.get("at"))
    trace = report.get("circuit_decision_trace") or {}
    start = timestamp(event.pop("cycle_started_at", trace.get("at", captured)))
    if captured is None or start is None or start > captured:
        return event
    phase = data.get("phase")
    sent = timestamp(data.get("sent_at"))
    history = data.get("events") if isinstance(data.get("events"), list) else []
    mark = next((m for m in reversed(history) if _is_circuit(m)
                 and (stamp := timestamp(m.get("at"))) is not None and start <= stamp <= captured
                 and _code(m.get("event"))), None)
    status = report.get("adaptive_circuit") or {}
    current_order = data.get("order") or {}
    proposal = report.get("order")
    at = start
    candidate = alternative = first_veto = None
    if mark:
        at = timestamp(mark["at"])
        reason = mark["event"]
        returning = reason in ("repli_circuit_confirme", "essai_unique_arret_operateur_confirme") or (phase == "returning" and sent == at)
        action = SESSION_ACTIONS.get(reason, "restore" if returning else "veto")
        candidate = mark.get("before" if returning else "want") if action != "observe" else None
        if action in ("confirmed", "restored"):
            proof = _receipt(mark, history, sent, returning)
            if proof:
                event["confirmation"] = proof
        elif action == "veto":
            first_veto = reason
    elif not enabled:
        action, reason = "observe", "pilotage_maison_desactive"
    elif not adaptive_enabled:
        action, reason = "observe", "circuit_adaptatif_desactive"
    else:
        # A captured transition has priority over the parallel evaluation for a future trial.
        # While awaiting an acknowledgement, that evaluation is not a second order or receipt.
        local_order = isinstance(proposal, dict) and not _is_candidate(proposal)
        blocker = None if local_order and not _is_candidate(current_order) else _code(report.get("dispatch_blocker"))
        if _is_candidate(current_order) and phase in ("pending", "returning", "active") and not blocker:
            return event
        if phase == "attention" and _is_candidate(current_order):
            blocker = _code(data.get("reason")) or blocker
        if phase == "attention" and data.get("reason") == "journal_illisible_preserve":
            blocker = "journal_illisible_preserve"
        if start <= (timestamp(trace.get("at")) or -1) <= captured:
            at = timestamp(trace["at"])
            trace_reason = None if local_order else _code(trace.get("reason"))
        else:
            trace_reason = None
        reason = _code((status.get("recheck") or {}).get("reason")) or blocker or trace_reason or _code(status.get("reason"))
        if reason == "ok":
            reason = blocker
        if not reason:
            return event
        if _is_candidate(proposal):
            candidate = proposal.get("want")
        if not blocker and reason in ("confort_fragile","marge_pieces_de_vie_insuffisante","marge_apres_essai_non_concluant"):
            action = "hold"
        elif blocker or reason not in POSITIVE:
            action, first_veto = "veto", reason
        elif _is_candidate(proposal):
            action = "propose"
        else:
            action = "observe"
        if reason in LOCAL_PRIORITY and isinstance(proposal, dict) and not _is_candidate(proposal):
            alternative = "Le coordinateur privilégie la correction locale proposée."
    observed = next((s for s in event.get("samples", ()) if isinstance(s, dict) and s.get("id") == "circuit_setting"
                     and s.get("origin") == "measured" and s.get("unit") == "°C"
                     and (t := timestamp(s.get("at"))) is not None and t <= at), None)
    decision = {"at": at, "action": action, "reason": reason, "first_veto": first_veto,
                "resume_condition": RESUME.get(first_veto), "alternative": alternative,
                "session_phase": phase if phase in ("idle", "pending", "active", "returning", "attention") else "unknown",
                "attribution": ("confirmed" if mark and action in ("confirmed", "restored")
                                else "not_confirmed" if reason in ("consigne_externe_ou_preuve_circuit_perdue",
                                     "programme_ou_propriete_circuit_modifie", "commande_circuit_non_confirmee_modbus")
                                else "unknown"),
                "candidate_setting": _setting(candidate, at), "observed_setting": observed, "confidence": "unknown"}
    if reason in ("deficit_source_ambiante_interdit_la_baisse", "deux_rapports_ambiants_attendus", "source_ambiante_indisponible",
                  "nouveau_releve_icon_attendu", "variation_icon_a_confirmer"):
        room = next((r for r in event.get("rooms", ()) if isinstance(r, dict)
                     and (r.get("reference_room") is True or r.get("label") == "Salon TV")), {})
        decision.update(room=room.get("room"), comfort_margin=room.get("comfort_margin"))
    if reason == "attente_reference_confort_eau_et_cycles":
        for key in ("reference_valid_s","reference_unknown_s","reference_cycles"):
            if type(status.get(key)) is int and status[key]>=0:
                decision[key] = status[key]
    event["decision"] = decision
    return event
