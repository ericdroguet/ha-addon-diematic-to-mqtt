"""ECS thermostat with persistent wall-clock heating allowance."""
import json, logging, os, time, signal
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import urlencode
from zoneinfo import ZoneInfo
from policy import Settings, HeatBudget, Proposal, budget_decision, recover_timer, fresh_temperature, offpeak_window
from red_priority import RedPriority, bridge_reading, relative_confirmed

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
LOG = logging.getLogger("ecs")
BASE = "http://supervisor/core/api"
DATA = Path("/data")
ENABLE = "input_boolean.ecs_hybride_actif"
TIMER = "timer.ecs_hybride_limite"
GUARD = "automation.ecs_hybride_parachute_electrique"
CUT_SCRIPT = "script.ecs_netatmo_coupure"
CUT_PAUSE = "timer.ecs_netatmo_pause_coupure"
START_PAUSE = 3600
START_RETRY_DELAY = 120
MAX_REPORT_AGE = 180
last_uncertain = False
SW = "switch.chauffe_eau"
POWER = "sensor.chauffe_eau_puissance"
DAY = "number.hot_water_temp_day"
NIGHT = "number.hot_water_temp_night"
TEMP = "sensor.hot_water_temp"
PUMP = "binary_sensor.hot_water_pump"
COLOR = "sensor.calendrier_tempo_couleur_actuelle"
PERIOD = "sensor.calendrier_tempo_periode"
AUTO = "input_boolean.ecs_automatique"
SEASON = "input_select.saison_ecs"
BOOST = "input_boolean.boost_ecs"
FAULT = "input_boolean.ecs_chauffe_inefficace"
OLD = ("automation.ecs_consigne_fioul_tempo",
       "automation.ecs_resistance_selon_tempo_et_temperature")
STOP = False

# /states can serve cached JSON after an unchanged report. Render the live
# State objects together from the Core cache, without asking the integration.
CORE_REPORTS_TEMPLATE = """
{% macro report(entity) -%}
  {{ ({'state': entity.state, 'last_reported': entity.last_reported.isoformat(),
       'last_updated': entity.last_updated.isoformat()}
      if entity is not none else none) | to_json }}
{%- endmacro %}
{"contactor": {{ report(states.switch.chauffe_eau) }},
 "power": {{ report(states.sensor.chauffe_eau_puissance) }}}
"""

def api(path, payload=None):
    req = Request(BASE + path, data=json.dumps(payload).encode() if payload is not None else None,
                  headers={"Authorization": "Bearer " + os.environ["SUPERVISOR_TOKEN"],
                           "Content-Type": "application/json"})
    with urlopen(req, timeout=8) as resp:
        return json.load(resp)

def get(entity):
    return api("/states/" + entity)["state"]

def read_states():
    return {record["entity_id"]: record for record in api("/states")}

def call(service, entity, **data):
    return api("/services/" + service, {"entity_id": entity, **data})

def fuel(target):
    for entity in (DAY, NIGHT):
        state = get(entity)
        if state in ("unknown", "unavailable"):
            continue
        if float(state) != target:
            call("number/set_value", entity, value=target)

def cut():
    """Do not send cloud commands for unknown/off states. OFF goes through HA's shared limiter."""
    global last_uncertain
    state = get(SW)
    if state == "off":
        last_uncertain = False
        if get(TIMER) != "idle":
            call("timer/cancel", TIMER)
        return True
    if state == "on" and get(CUT_PAUSE) == "idle" and get(CUT_SCRIPT) == "off":
        call("script/turn_on", CUT_SCRIPT)
    if not last_uncertain:
        last_uncertain = True
        LOG.warning("Coupure non confirmée (%s) : aucun ordre direct Netatmo", state)
        try:
            api("/services/persistent_notification/create",
                {"notification_id": "ecs_netatmo_incertain", "title": "ECS : état électrique non confirmé",
                 "message": "Vérifier le contacteur dans Home + Control ou localement. Ne pas considérer la coupure garantie."})
        except Exception:
            LOG.warning("Notification locale indisponible")
    return False

def set_start_pause(until):
    path = DATA / "netatmo_pause.tmp"
    with path.open("w") as f:
        json.dump({"until": until}, f)
        f.flush()
        os.fsync(f.fileno())
    path.replace(DATA / "netatmo_pause.json")

def get_start_pause():
    try:
        return float(json.loads((DATA / "netatmo_pause.json").read_text())["until"])
    except FileNotFoundError:
        return 0
    except (OSError, ValueError, TypeError, KeyError):
        return time.time() + START_PAUSE

def confirm_start(timeout=45):
    """Wait for cached HA feedback, never poll or retry the cloud."""
    deadline = time.monotonic() + timeout
    while not STOP and time.monotonic() < deadline:
        if (get(TIMER) != "active" or get(ENABLE) != "on" or get(GUARD) != "on"
                or get(PUMP) != "off" or get(BOOST) != "off" or get(FAULT) != "off"
                or get(CUT_SCRIPT) != "off" or get(CUT_PAUSE) != "idle"
                or not 48 <= float(get(TEMP)) < 55
                or get(COLOR) not in ("bleu", "blanc", "rouge")
                or get(PERIOD) not in ("hp", "hc")
                or (get(COLOR) == "rouge" and get(PERIOD) == "hp")):
            return False
        if get(SW) == "on":
            return True
        time.sleep(3)
    return False

def stop(sig, frame):
    global STOP
    STOP = True

def official(records, now):
    local = datetime.fromtimestamp(now, ZoneInfo("Europe/Paris"))
    date = (local.date() - timedelta(days=1) if local.hour < 6 else local.date()).isoformat()
    attrs = records.get(COLOR, {}).get("attributes", {})
    return (attrs.get("officielle") is True and attrs.get("date") == date
            and records.get(PERIOD, {}).get("state") == ("hc" if local.hour >= 22 or local.hour < 6 else "hp"))

def validity_blocker(records, now, temp):
    def val(entity):
        return records.get(entity, {}).get("state")

    checks = (
        ("autorisation", val(ENABLE) == "on"),
        ("parachute", val(GUARD) == "on"),
        ("anciennes_automatisations", all(val(entity) == "off" for entity in OLD)),
        ("mode_mixte", val(AUTO) == "on" and val(SEASON) == "Hiver - Mixte"),
        ("dérogation_manuelle", val(BOOST) == "off"),
        ("défaut_chauffe", val(FAULT) == "off"),
        ("tempo", official(records, now) and val(COLOR) in ("bleu", "blanc", "rouge")),
        ("température_diematic", temp is not None),
        ("état_pompe", val(PUMP) in ("on", "off")),
        ("état_contacteur", val(SW) in ("on", "off")),
        ("état_minuterie", val(TIMER) in ("idle", "active")),
        ("état_coupure", val(CUT_SCRIPT) in ("on", "off") and val(CUT_PAUSE) in ("active", "idle")),
    )
    return next((reason for reason, passed in checks if not passed), None)

def matches_number(state, expected):
    try:
        return isinstance(state, str) and float(state) == expected
    except ValueError:
        return False

def state_timestamp(record, field):
    try:
        stamp = datetime.fromisoformat(record[field])
        if stamp.tzinfo is not None:
            return stamp.timestamp()
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        pass
    return None

def live_zero_proof(records):
    evidence = {"source": "core.last_reported", "contactor_age_s": None, "power_age_s": None}
    try:
        reports = api("/template", {"template": CORE_REPORTS_TEMPLATE})
    except (OSError, ValueError):
        return "preuve_core_indisponible", evidence
    now = time.time()
    if not isinstance(reports, dict):
        return "preuve_core_indisponible", evidence

    blocker = None
    for name, entity in (("contactor", SW), ("power", POWER)):
        report = reports.get(name)
        reported = state_timestamp(report, "last_reported")
        age = now - reported if reported is not None else None
        evidence[name + "_age_s"] = round(age, 1) if age is not None else None
        if blocker is not None:
            continue
        if age is None:
            blocker = name + "_horodatage_indisponible"
        elif not 0 <= age <= MAX_REPORT_AGE:
            blocker = name + "_horodatage_hors_limite"
        else:
            snapshot = records.get(entity, {})
            updated = state_timestamp(report, "last_updated")
            if updated is None or updated > reported or updated != state_timestamp(snapshot, "last_updated"):
                blocker = name + "_instantané_incohérent"
                continue
            values = (report.get("state"), snapshot.get("state"))
            compatible = all(value == "off" for value in values) if entity == SW else all(
                matches_number(value, 0) for value in values)
            if not compatible:
                blocker = name + "_état_incompatible"
    return blocker, evidence

def final_blocker(records, now, timer_state, require_relative):
    def val(entity):
        return records.get(entity, {}).get("state")

    temp = fresh_temperature(records, now)
    blocker = validity_blocker(records, now, temp)
    if blocker is not None:
        return blocker
    if require_relative:
        proof = bridge_reading(records, now)
        if not relative_confirmed(proof) or proof["hot_water_pump"] != "off":
            return "priorité_relative_ou_pompe_non_confirmée"
    checks = (
        ("consignes_fioul", matches_number(val(DAY), 50) and matches_number(val(NIGHT), 50)),
        ("pompe_active", val(PUMP) == "off"),
        ("contacteur", val(SW) == "off"),
        ("minuterie", val(TIMER) == timer_state),
        ("pause_coupure", val(CUT_PAUSE) == "idle" and val(CUT_SCRIPT) == "off"),
        ("plage_température", 50 <= temp < 55),
        ("rouge_hp", not (val(COLOR) == "rouge" and val(PERIOD) == "hp")),
    )
    return next((reason for reason, passed in checks if not passed), None)

def read_start_check(timer_state, require_relative):
    try:
        records = read_states()
    except (OSError, ValueError, KeyError, TypeError):
        return "relecture_indisponible", None
    blocker = final_blocker(records, time.time(), timer_state, require_relative)
    if blocker is not None:
        return "relecture_" + blocker, None
    blocker, evidence = live_zero_proof(records)
    if blocker is not None:
        return blocker, evidence
    blocker = final_blocker(records, time.time(), timer_state, require_relative)
    return ("relecture_" + blocker if blocker is not None else None), evidence

def timer_duration(budget, settings, now):
    deadline = min(budget.deadline, budget.started + settings.electric_max_minutes * 60)
    return min(7140, int(deadline - now) - 60)

def save_budget(budget):
    p = DATA / "heat_budget.tmp"
    with p.open("w") as f:
        json.dump(asdict(budget), f)
        f.flush()
        os.fsync(f.fileno())
    p.replace(DATA / "heat_budget.json")

def load_budget(now, settings):
    path = DATA / "heat_budget.json"
    try:
        b = HeatBudget(**json.loads(path.read_text()))
        if (type(b.finished) is not bool
                or b.outcome not in (None, "complete", "expired")
                or (b.outcome is not None and not b.finished)
                or (b.outcome == "expired" and b.deadline is None)
                or (b.started is None) != (b.deadline is None)
                or (b.started is not None and not 0 <= b.started <= now
                    < b.started + 86400 * 365
                    and not b.finished)
                or (b.deadline is not None and not 0 <= b.started < b.deadline <= b.started + 7200)):
            raise ValueError("budget invalide")
        return b
    except FileNotFoundError:
        pass
    except (ValueError, TypeError, OSError):
        LOG.error("Budget illisible : attente nouvelle recharge")
        slot = offpeak_window(now)
        return HeatBudget(started=now-7200, deadline=now, finished=True,
                          slot=slot.date().isoformat() if slot else None)
    # Once only: recover the real timer deadline from the recorder, not a new 2 h.
    try:
        start = datetime.fromtimestamp(now-10800, ZoneInfo("UTC")).isoformat()
        ids = ",".join((TIMER, SW, TEMP))
        history = api("/history/period/" + start + "?" + urlencode({"filter_entity_id": ids}))
        b = recover_timer(history, now, settings)
        if b is not None:
            LOG.info("Échéance originale récupérée : %s", datetime.fromtimestamp(b.deadline, ZoneInfo("Europe/Paris")))
            return b
    except Exception as exc:
        LOG.warning("Migration historique indisponible : %s", exc)
    # A previous allowance may be consumed. No additional electricity in this
    # window without evidence of a new recharge; a later night/cold draw re-arms.
    slot = offpeak_window(now)
    return HeatBudget(started=now-7200, deadline=now, finished=True,
                      slot=slot.date().isoformat() if slot else None)

def main():
    global STOP
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    opts = json.loads((DATA / "options.json").read_text())
    settings = Settings(**{k: int(opts[k]) for k in asdict(Settings())})
    interval = max(10, min(30, int(opts["poll_seconds"])))
    red = RedPriority(DATA / "red_priority.json", opts.get("red_peak_priority") is True)
    b = load_budget(time.time(), settings)
    save_budget(b)
    next_start = get_start_pause()
    owned = False
    last = None
    last_log = 0
    LOG.info("ECS 0.2.4 : thermostat 50/55 et dérogation rouge HP facultative")
    try:
        while not STOP:
            try:
                rec = read_states()
                now = time.time()
                def val(e): return rec.get(e, {}).get("state")
                temp = fresh_temperature(rec, now)
                red_proof = red.observe(rec, now)
                enabled = val(ENABLE) == "on"
                # Independent HA boost owns the contactor and its own timer.
                # Never compete with a valid manual request, even if auto is disabled.
                if val(BOOST) == "on":
                    owned = False
                    manual_safe = (val(GUARD) == "on" and official(rec, now)
                                   and val(FAULT) == "off" and temp is not None
                                   and 0 < temp < 55
                                   and val(COLOR) in ("bleu", "blanc", "rouge")
                                   and not (val(COLOR) == "rouge" and val(PERIOD) == "hp"))
                    if manual_safe:
                        fuel(50)
                    else:
                        call("input_boolean/turn_off", BOOST)
                        cut()
                        fuel(55)
                    if last != ("manual", manual_safe):
                        LOG.info("Dérogation manuelle : %s", "prioritaire" if manual_safe else "arrêt sécurité")
                        last = ("manual", manual_safe)
                    time.sleep(interval)
                    continue
                blocker = validity_blocker(rec, now, temp)
                valid = blocker is None
                proof = None
                red_hp = valid and val(COLOR) == "rouge" and val(PERIOD) == "hp"
                require_relative = red.enabled or red.record is not None
                handoff = red.handoff(red_proof, now, temp, settings.rearm_below) if valid and not red_hp else None
                if handoff is not None:
                    phase, target, reason = handoff
                    proposal = Proposal(phase, target, False, reason)
                else:
                    proposal = budget_decision(b, settings, now=now, temp=temp, color=val(COLOR),
                                               period=val(PERIOD), pump=val(PUMP), valid=valid)
                save_budget(b)
                controlled = enabled and val(SEASON) == "Hiver - Mixte"
                if not valid:
                    if owned or controlled:
                        cut()
                        fuel(55)
                    owned = False
                else:
                    owned = True
                    if not proposal.electric:
                        blocker = proposal.reason
                        cut()
                        fuel(50 if proposal.phase == "expired" and val(PERIOD) == "hc" else proposal.fuel_target)
                        if (red_hp and settings.fuel_target <= temp and val(PUMP) == "on"
                                and val(SW) == "off" and val(TIMER) == "idle"
                                and all(matches_number(val(entity), 55) for entity in (DAY, NIGHT))):
                            payload = red.request(red_proof, time.time())
                            if payload is not None:
                                api("/services/mqtt/publish", payload)
                                LOG.info("Demande de dérogation rouge HP transmise au pont")
                    elif val(SW) == "on":
                        # Only an owned, bounded, running allowance may continue.
                        if (b.deadline is None or val(TIMER) != "active"
                                or val(DAY) not in ("50","50.0") or val(NIGHT) not in ("50","50.0")):
                            blocker = "complément_en_cours_non_borné"
                            cut()
                            fuel(55)
                    else:
                        # Cancel a stale timer only with contactor confirmed OFF.
                        cut()
                        fuel(50)
                        if not time.time() >= next_start:
                            blocker = "pause_redémarrage"
                        elif val(CUT_PAUSE) != "idle" or val(CUT_SCRIPT) != "off":
                            blocker = "pause_coupure"
                        else:
                            blocker, proof = read_start_check("idle", require_relative)
                        if blocker is None and not STOP:
                            if b.deadline is None:
                                b.started = time.time()
                                b.deadline = b.started + settings.electric_max_minutes * 60
                                slot = offpeak_window(b.started)
                                b.slot = slot.date().isoformat() if slot else b.slot
                                save_budget(b)
                            seconds = timer_duration(b, settings, time.time())
                            if seconds <= 0:
                                blocker = "budget_insuffisant"
                            else:
                                # An ambiguous timer or ON request must not be retried each poll.
                                next_start = time.time() + START_PAUSE
                                set_start_pause(next_start)
                                call("timer/start", TIMER, duration=seconds)
                                blocker, proof = read_start_check("active", require_relative)
                                if blocker is None and timer_duration(b, settings, time.time()) <= 0:
                                    blocker = "budget_insuffisant"
                                if blocker is not None or STOP:
                                    # No ON attempt was sent. Leave the parachute armed if OFF is uncertain.
                                    if get(SW) == "off" and get(TIMER) == "active":
                                        call("timer/cancel", TIMER)
                                else:
                                    call("switch/turn_on", SW)
                                    if not confirm_start():
                                        raise RuntimeError("contacteur non confirmé")
                                    next_start = time.time() + START_RETRY_DELAY
                                    set_start_pause(next_start)
                                    LOG.info("Complément électrique autorisé, limite restante %s secondes", seconds)
                now = time.time()
                red_status = (red_proof or {}).get("ecs_priority_override")
                red_status = red_status.get("state") if isinstance(red_status, dict) else None
                event = {"phase": proposal.phase, "reason": proposal.reason, "active": valid,
                         "temp": temp, "color": val(COLOR), "period": val(PERIOD), "pump": val(PUMP),
                         "resistance": val(SW), "day": val(DAY), "night": val(NIGHT),
                         "power": val(POWER), "electric_start_blocker": blocker, "electric_proof": proof,
                         "red_priority_status": red_status,
                         "remaining": max(0,int(b.deadline-now)) if b.deadline else 0,
                         "netatmo_pause_seconds": max(0,int(next_start-now))}
                key = (proposal.phase, proposal.reason, valid, val(DAY), val(SW), blocker,
                       proof["source"] if proof else None, red_status)
                if key != last or now-last_log >= 300:
                    LOG.info("%s", json.dumps(event, ensure_ascii=False))
                    last,last_log = key,now
            except Exception as exc:
                LOG.error("Contrôle suspendu : %s", exc)
                if owned:
                    try:
                        cut()
                    except Exception:
                        LOG.exception("Coupure non confirmée")
                    try:
                        fuel(55)
                    except Exception:
                        LOG.exception("Secours fioul non confirmé")
            time.sleep(interval)
    finally:
        if owned:
            try:
                cut()
                fuel(55)
            except Exception:
                LOG.exception("Arrêt : vérifier coupure")
        save_budget(b)

if __name__ == "__main__":
    main()
