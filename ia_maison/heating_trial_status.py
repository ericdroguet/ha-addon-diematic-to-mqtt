"""Read-only summaries of the operator selection, single-trial ledger and bridge heartbeat."""
STATES = ("not_selected", "disarmed", "armed", "pending", "active", "returning", "restored",
          "uncertain", "manual", "expired", "cancelled", "restored_history")
GUARD_STATES = ("idle", "awaiting_start", "active", "return_pending", "awaiting_return",
                "restored", "restored_history", "unverified", "cancelled")
GUARD_SOURCES = ("controller_return", "operator_stop", "bridge_deadline")
STOP_STATES = ("requested", "accepted", "confirmed")
MODES = ("disabled", "disarmed", "armed")
RETURN_REASONS = ("essai_unique_echeance", "essai_unique_desarme", "essai_unique_redemarre",
                  "essai_unique_preuves_perdues", "confort_degrade", "essai_unique_restitue_par_le_pont",
                  "essai_unique_arrete_au_pont", "essai_unique_annule_par_arret_operateur",
                  "essai_unique_confirmation_incertaine",
                  "essai_unique_restitution_historique_confirmee", "programme_ou_propriete_circuit_modifie",
                  "mesure_confort_non_confirmee", "deficit_present_avant_confirmation", "contexte_modifie")


def selection(raw):
    """None preserves the existing controller; invalid explicit choices cannot arm it."""
    if raw == "disabled":
        return None
    return "armed" if raw == "armed" else "disarmed"


def capture(session, rows, now, house):
    """Read the producer heartbeat already present in the current snapshot."""
    info = session.get("supervised_circuit_trial")
    if not isinstance(info, dict):
        return None
    captured = {"state": info.get("state") if info.get("state") in STATES else "unknown",
                "enabled_mode": info.get("enabled_mode") if info.get("enabled_mode") in MODES else "unknown",
                "return_reason": info.get("return_reason") if info.get("return_reason") in RETURN_REASONS else None}
    for key, allowed in (("operator_stop",STOP_STATES), ("return_source",GUARD_SOURCES)):
        captured[key] = info.get(key) if info.get(key) in allowed else None
    for key in ("armed_at", "arm_expires_at", "started_at", "deadline", "returned_at", "stop_at"):
        value = info.get(key)
        captured[key] = value if type(value) in (int,float) and 0 <= value < 253402300800 else None
    at, proof = house.modbus_proof(rows, now)
    bridge, _ = house.circuit_channel(proof) if at is not None and at <= now and not proof.get("restored") else ({}, None)
    state = bridge.get("state")
    guard = bridge.get("trial_guard")
    guard_state = guard.get("state") if isinstance(guard, dict) else None
    guard_source = guard.get("source") if isinstance(guard, dict) else None
    capable = type(bridge.get("trial_guard_version")) is int and bridge["trial_guard_version"] == 2
    captured.update(bridge="available" if bridge else "unavailable", bridge_at=at if bridge else None,
                    guard_capable=capable if bridge else None,
                    guard_state=guard_state if guard_state in GUARD_STATES else None,
                    guard_source=guard_source if guard_state in ("restored","restored_history") and guard_source in GUARD_SOURCES else None,
                    bridge_ready=state == "ready" if bridge else None,
                    stop_durable=info.get("stop_durable") if type(info.get("stop_durable")) is bool else None)
    return captured


def project(raw, at, previous, *, timestamp, iso):
    """Do not export bridge IDs, command envelopes or ownership credentials."""
    if not isinstance(raw, dict):
        return previous
    result = {"observed_at": iso(at)}
    for key, permitted in (("state", STATES), ("enabled_mode", MODES),
                           ("bridge", ("available", "unavailable")), ("guard_state", GUARD_STATES),
                           ("guard_source", GUARD_SOURCES), ("return_source", GUARD_SOURCES), ("operator_stop", STOP_STATES)):
        value = raw.get(key)
        result[key] = value if value in permitted else "unknown"
    for key in ("guard_capable", "bridge_ready", "stop_durable"):
        value = raw.get(key)
        result[key] = value if type(value) is bool else None
    for key in ("armed_at", "started_at", "returned_at", "bridge_at", "stop_at"):
        value = timestamp(raw.get(key))
        result[key] = iso(value) if value is not None and value <= at else None
    # The deadline belongs to an already observed dispatch. It may be in the future.
    for key, initial in (("deadline", "started_at"), ("arm_expires_at", "armed_at")):
        start = timestamp(result[initial])
        limit = timestamp(raw.get(key))
        result[key] = iso(limit) if start is not None and limit is not None and start < limit else None
    reason = raw.get("return_reason")
    result["return_reason"] = reason if reason in RETURN_REASONS else None
    change = (previous or {}).get("bridge_changed_at")
    if previous and previous["bridge"] != result["bridge"]:
        change = iso(at)
    result["bridge_changed_at"] = change
    return result
