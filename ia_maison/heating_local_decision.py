"""Attach the coordinator's decision to a passive observation, without issuing commands."""
import re

import circuit_c
from heating_journal import decision_context, timestamp
from heating_observations import room_label
from house_control import DANFOSS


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
    "quarantaine_danfoss": "Vérifier la consigne de cette pièce et son programme Danfoss.",
    "historique_danfoss_non_probant": "Vérifier la consigne de la pièce avant de tenter un retour.",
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
MAINTAIN = {"confort_fragile", "marge_pieces_de_vie_insuffisante", "marge_apres_essai_non_concluant",
            "demande_c_stable", "pause_avant_nouvel_essai"}
LOCAL_ROOMS = {zone: room_label(zone, i) for i, zone in enumerate(DANFOSS, 1)}
LOCAL_ACTIONS = {"intention_commande": "propose", "commande_confirmee_dans_ha": "confirmed",
                 "intention_retour": "restore", "retour_confirme_dans_ha": "restored",
                 "consigne_initiale_deja_retablie": "observe", "consigne_nouveau_creneau_confirmee": "observe",
                 "consigne_initiale_retablie_en_mode_manuel": "observe",
                 "effet_danfoss_observe_apres_restitution": "observe"}


def _open_returns(data, captured):
    """Project only a known room, the initial readings and an approved diagnostic."""
    incidents = data.get("danfoss_incidents")
    if not isinstance(incidents, dict):
        return []
    alerts = []
    for zone, room in LOCAL_ROOMS.items():
        incident = incidents.get(zone)
        if not isinstance(incident, dict):
            continue
        at = timestamp(incident.get("opened_at"))
        resolved = timestamp(incident.get("resolved_at"))
        if at is None or at > captured or (resolved is not None and resolved <= captured):
            continue
        cause = "Le retour à la consigne du programme reste à vérifier."
        if incident.get("recorder_reason") == "changement_thermostat_non_thermique":
            cause = "Le pilote n’a pas reconnu un changement d’état du thermostat."
        elif incident.get("reason") == "historique_danfoss_non_probant":
            cause = "L’historique ne permet pas d’attribuer la consigne au pilote."
        elif incident.get("reason") == "retour_impossible_etat_indisponible":
            cause = "Le thermostat était indisponible au moment du retour."
        elif incident.get("confirmation_blocker"):
            cause = "Home Assistant n’a pas confirmé la commande de façon certaine."
        values = []
        for key, label in (("initial_setpoint", "Initiale"), ("requested_setpoint", "Demandée"),
                           ("observed_setpoint", "Lue à l’ouverture")):
            value = incident.get(key)
            if type(value) in (float, int) and 0 <= value <= 40:
                values.append(f"{label} {value:g} °C".replace(".", ","))
        alerts.append({"at": at, "room": room, "explanation": cause, "settings": " · ".join(values)})
    return alerts


def _code(raw):
    return raw if isinstance(raw, str) and re.fullmatch(r"[a-z][a-z_0-9]{1,120}", raw) else None


def _setting(value, at):
    if not circuit_c.setting(value):
        return None
    return {"value": value, "unit": "°C", "at": at, "origin": "derived", "confidence": "unknown"}


def _is_circuit(mark):
    return isinstance(mark, dict) and mark.get("zone") in circuit_c.REGISTERS.values()


def _local_room(order):
    if isinstance(order, dict) and isinstance(order.get("zone"), str):
        return LOCAL_ROOMS.get(order["zone"])
    return None


def _transition(order, returning):
    # Do not publish arbitrary ledger fields, names, context IDs or sensor identifiers.
    result = {}
    room = _local_room(order)
    if room:
        result.update(local=True, room=room)
    for key, field in (("before_c", "want" if returning else "before"),
                       ("target_c", "before" if returning else "want"),
                       ("start_temp", "start_temp"), ("end_temp", "end_temp")):
        value = order.get(field)
        if type(value) in (float, int) and -50 <= value <= 100:
            result[key] = value
    if room and _code(order.get("evaluation")):
        result["evaluation"] = order["evaluation"]
    return result


def _is_candidate(order):
    return isinstance(order, dict) and order.get("adaptive_c") is True


def _receipt(mark, history, sent_at, returning):
    if sent_at is None or sent_at > timestamp(mark["at"]):
        return None
    for previous in reversed(history):
        if (not isinstance(previous, dict) or timestamp(previous.get("at")) != sent_at
            or previous.get("zone") != mark.get("zone")
            or (previous.get("before"), previous.get("want")) != (mark.get("before"), mark.get("want"))):
            continue
        reason = _code(previous.get("event"))
        local = _local_room(mark)
        if local:
            if reason != ("intention_retour" if returning else "intention_commande"):
                continue
        elif (reason is None or reason in SESSION_ACTIONS and reason != "intention_palier_circuit"
              or returning == (reason == "intention_palier_circuit")):
            continue
        before, target = mark.get("before"), mark.get("want")
        if ((local and all(type(v) in (int, float) and 0 <= v <= 40 for v in (before, target)))
            or not local and circuit_c.setting(before) and circuit_c.setting(target)):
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
    alerts = _open_returns(data, captured)
    if alerts:
        event["open_returns"] = alerts
    phase = data.get("phase")
    sent = timestamp(data.get("sent_at"))
    history = data.get("events") if isinstance(data.get("events"), list) else []
    mark = next((m for m in reversed(history) if (_is_circuit(m) or _local_room(m))
                 and (stamp := timestamp(m.get("at"))) is not None and start <= stamp <= captured
                 and _code(m.get("event"))), None)
    status = report.get("adaptive_circuit") or {}
    current_order = data.get("order") or {}
    proposal = report.get("order")
    at = start
    candidate = first_veto = None
    details = {}
    context = {}
    if mark:
        at = timestamp(mark["at"])
        reason = mark["event"]
        local = _local_room(mark)
        returning = reason in ("repli_circuit_confirme", "essai_unique_arret_operateur_confirme",
                               "intention_retour", "retour_confirme_dans_ha", "consigne_initiale_deja_retablie",
                               "consigne_nouveau_creneau_confirmee") or (phase == "returning" and sent == at)
        context = decision_context(mark, returning=returning)
        if local:
            action = LOCAL_ACTIONS.get(reason, "veto")
            if reason in ("intention_commande", "intention_retour") and sent == at:
                # The intent is persisted before I/O, even when authentication fails.
                receipt = data.get("receipt")
                if isinstance(receipt, dict) and receipt.get(mark["zone"]):
                    action = "restore" if returning else "apply"
                    reason = "confirmation_retour_attendue" if returning else "confirmation_commande_attendue"
                elif data.get("danfoss_dispatch"):
                    action = "veto"
                    reason = _code(data["danfoss_dispatch"]) or "service_ha_sans_contexte_attribuable"
                    context["explanation"] = None
        else:
            action = SESSION_ACTIONS.get(reason, "restore" if returning else "veto")
            if (sent == at and data.get("circuit_command")
                and data.get("circuit_published") == data["circuit_command"]
                and (reason == "intention_palier_circuit" or returning and phase == "returning")):
                action = "restore" if returning else "apply"
                reason = "confirmation_retour_attendue" if returning else "confirmation_commande_attendue"
            candidate = mark.get("before" if returning else "want") if action != "observe" else None
        details = _transition(mark, returning)
        if reason == "quarantaine_danfoss":
            # A quarantined order was not reissued. Show the incident, not its original proposal.
            alert = next((a for a in alerts if a["room"] == local and a["at"] == at), None)
            if alert:
                context = {"explanation": (alert["explanation"] + " " + alert["settings"]).strip()}
                details.pop("before_c", None)
                details.pop("target_c", None)
        if reason in ("consigne_nouveau_creneau_confirmee", "effet_danfoss_observe_apres_restitution"):
            # The next slot may use a different target. A later thermal result is not a new order either.
            details.pop("before_c", None)
            details.pop("target_c", None)
            context = {}
        if action == "restored" and not local:
            regime = next(k for k, zone in circuit_c.REGISTERS.items() if zone == mark["zone"])
            record = (data.get("circuit_c") or {}).get(regime) or {}
            context["retry_after"] = timestamp(record.get("retry_after"))
        if action in ("confirmed", "restored"):
            proof = _receipt(mark, history, sent, returning)
            if proof:
                event["confirmation"] = proof
        elif action == "veto":
            first_veto = reason
    elif (phase in ("pending", "returning", "active", "attention")
          and (_local_room(current_order) or _is_circuit(current_order)) and sent is not None and sent <= captured):
        # A later poll updates the current state without manufacturing another confirmation.
        returning = phase == "returning"
        action = "observe"
        blocker = _code(report.get("dispatch_blocker"))
        if phase == "attention" or (phase == "active" and blocker):
            action = "veto"
            first_veto = reason = blocker or _code(data.get("reason")) or "verification_manuelle"
        elif phase == "active":
            reason = "correction_locale_en_cours" if _local_room(current_order) else "palier_circuit_en_cours"
        else:
            reason = "confirmation_retour_attendue" if returning else "confirmation_commande_attendue"
        context = {} if first_veto else decision_context(current_order, returning=returning)
        details = _transition(current_order, returning)
        details["ongoing"] = not first_veto
        if not _local_room(current_order):
            candidate = details.get("target_c")
    elif not enabled:
        action, reason = "observe", "pilotage_maison_desactive"
    elif _local_room(proposal) and phase == "idle":
        first_veto = _code(report.get("dispatch_blocker"))
        action = "veto" if first_veto else "propose"
        reason = first_veto or _code(report.get("reason")) or "correction_locale_proposee"
        context = decision_context(proposal)
        details = _transition(proposal, False)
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
        if not blocker and reason in MAINTAIN:
            action = "hold"
        elif not blocker and reason == "confirmation_tendance_c":
            action = "observe"
        elif blocker or reason not in POSITIVE:
            action, first_veto = "veto", reason
        elif _is_candidate(proposal):
            action = "propose"
        else:
            action = "observe"
        for source in (status.get("recheck") or {}, status, trace if trace_reason else {}):
            if source.get("reason") == reason:
                context.update({k: v for k, v in decision_context(source).items() if v is not None and k not in context})
        if reason in LOCAL_PRIORITY and local_order:
            context.setdefault("alternative", "Le coordinateur privilégie la correction locale proposée.")
    observed = next((s for s in event.get("samples", ()) if isinstance(s, dict) and s.get("id") == "circuit_setting"
                     and s.get("origin") == "measured" and s.get("unit") == "°C"
                     and (t := timestamp(s.get("at"))) is not None and t <= at), None)
    decision = {"at": at, "action": action, "reason": reason, "first_veto": first_veto,
                "resume_condition": RESUME.get(first_veto), "alternative": None, **context, **details,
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
