"""ECS 0.2.1: live thermostat with persistent wall-clock heating allowance."""
import json, logging, os, time, signal
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import urlencode
from zoneinfo import ZoneInfo
from policy import Settings, HeatBudget, budget_decision, recover_timer, fresh_temperature, offpeak_window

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
last_uncertain = False
SW = "switch.chauffe_eau"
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

def api(path, payload=None):
    req = Request(BASE + path, data=json.dumps(payload).encode() if payload is not None else None,
                  headers={"Authorization": "Bearer " + os.environ["SUPERVISOR_TOKEN"],
                           "Content-Type": "application/json"})
    with urlopen(req, timeout=8) as resp:
        return json.load(resp)

def get(entity):
    return api("/states/" + entity)["state"]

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
        if ((b.started is None) != (b.deadline is None)
                or (b.started is not None and not 0 <= b.started <= now
                    < b.started + 86400 * 365
                    and not b.finished)
                or (b.deadline is not None and not b.started < b.deadline <= b.started + 7200)):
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
    b = load_budget(time.time(), settings)
    save_budget(b)
    next_start = get_start_pause()
    owned = False
    last = None
    last_log = 0
    LOG.info("ECS 0.2.1 : thermostat 50/55, échéance persistante, reprise sur conditions réelles")
    try:
        while not STOP:
            now = time.time()
            try:
                rec = {r["entity_id"]: r for r in api("/states")}
                def val(e): return rec.get(e, {}).get("state")
                temp = fresh_temperature(rec, now)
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
                valid = (enabled and val(GUARD) == "on" and all(val(e) == "off" for e in OLD)
                         and val(AUTO) == "on" and val(SEASON) == "Hiver - Mixte"
                         and val(BOOST) == "off" and val(FAULT) == "off"
                         and official(rec, now) and temp is not None
                         and val(PUMP) in ("on", "off") and val(SW) in ("on", "off")
                         and val(TIMER) in ("idle", "active")
                         and val(COLOR) in ("bleu", "blanc", "rouge")
                         and val(CUT_SCRIPT) in ("on", "off") and val(CUT_PAUSE) in ("active", "idle"))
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
                        cut()
                        fuel(50 if proposal.phase == "expired" and val(PERIOD) == "hc" else proposal.fuel_target)
                    elif val(SW) == "on":
                        # Only an owned, bounded, running allowance may continue.
                        if (b.deadline is None or val(TIMER) != "active"
                                or val(DAY) not in ("50","50.0") or val(NIGHT) not in ("50","50.0")):
                            cut()
                            fuel(55)
                    else:
                        # Cancel a stale timer only with contactor confirmed OFF.
                        cut()
                        fuel(50)
                        def fresh_zero():
                            try:
                                for e in (SW, "sensor.chauffe_eau_puissance"):
                                    r = rec[e]
                                    stamp = datetime.fromisoformat(r.get("last_reported") or r["last_updated"]).timestamp()
                                    if not 0 <= now-stamp <= 180:
                                        return False
                                return float(val("sensor.chauffe_eau_puissance")) == 0
                            except (ValueError, KeyError, TypeError):
                                return False
                        if (now >= next_start and fresh_zero()
                                and val(CUT_PAUSE) == "idle" and val(CUT_SCRIPT) == "off"
                                and float(get(DAY)) == float(get(NIGHT)) == 50 and get(PUMP) == "off"
                                and get(ENABLE) == get(GUARD) == "on" and get(SW) == "off"
                                and get(TIMER) == "idle" and get(CUT_PAUSE) == "idle"
                                and get(CUT_SCRIPT) == "off" and get(FAULT) == "off"
                                and get(BOOST) == "off" and get(AUTO) == "on"
                                and get(SEASON) == "Hiver - Mixte"
                                and 50 <= float(get(TEMP)) < 55
                                and get(COLOR) in ("bleu","blanc","rouge") and get(PERIOD) in ("hp","hc")
                                and not (get(COLOR) == "rouge" and get(PERIOD) == "hp")):
                            if b.deadline is None:
                                b.started = time.time()
                                b.deadline = b.started + settings.electric_max_minutes * 60
                                slot = offpeak_window(b.started)
                                b.slot = slot.date().isoformat() if slot else b.slot
                                save_budget(b)
                            seconds = min(7140, int(min(b.deadline, b.started + settings.electric_max_minutes*60)-time.time())-60)
                            if seconds > 0:
                                call("timer/start", TIMER, duration=seconds)
                                if get(TIMER) != "active" or get(ENABLE) != "on" or get(GUARD) != "on":
                                    raise RuntimeError("parachute non confirmé")
                                next_start = time.time() + START_PAUSE
                                set_start_pause(next_start)
                                call("switch/turn_on", SW)
                                if not confirm_start():
                                    raise RuntimeError("contacteur non confirmé")
                                # Minimum 2 min between successful ON commands; 60 min on ambiguity.
                                next_start = time.time() + 120
                                set_start_pause(next_start)
                                LOG.info("Complément électrique autorisé, limite restante %s secondes", seconds)
                event = {"phase": proposal.phase, "reason": proposal.reason, "active": valid,
                         "temp": temp, "color": val(COLOR), "period": val(PERIOD), "pump": val(PUMP),
                         "resistance": val(SW), "day": val(DAY), "night": val(NIGHT),
                         "power": val("sensor.chauffe_eau_puissance"),
                         "remaining": max(0,int(b.deadline-now)) if b.deadline else 0,
                         "netatmo_pause_seconds": max(0,int(next_start-now))}
                key = (event["phase"],event["reason"],event["active"],event["day"],event["resistance"])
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
