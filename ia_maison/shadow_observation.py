"""One-way comparison fed by the existing cache, with no command backend."""
from copy import deepcopy
import json
from pathlib import Path
from queue import Queue, Empty, Full
from tempfile import TemporaryDirectory
import threading

import house_control as h
import hydraulic
import inertia
import weather_forecast
from shadow_autonomy import AutonomousReplay
from shadow_memory import TrialMemory
from shadow_morning_log import MorningLog


def status(state, message, **facts):
    return dict(enabled=True, control=False, state=state, message=message, **facts)


def unavailable():
    return status("unavailable", "Observation V2 indisponible. Aucune hypothèse en cours.")


def start(root, options, profiles, publish, interval, adaptive_c, ambient_sources):
    if options.get("v2_observation_enabled") is not True:
        return None
    secondary = options.get("v2_secondary_rooms", [])
    inhibited = options.get("inhibited_boost_rooms", [])
    if (interval != 60 or not adaptive_c or options.get("chambre_valeric_danfoss") is not True
            or ambient_sources != {h.SALON: h.SALON} or not isinstance(secondary, list)
            or not set(secondary).issubset(set(h.DANFOSS) - {h.SALON})
            or not isinstance(inhibited, list) or not set(inhibited).issubset({*h.DANFOSS, h.EVE})):
        publish(v2_observation=status("unavailable", "Vérifier le programme C, Danfoss, Icon, "
                                      "les zones sélectionnées et la collecte à 60 secondes."))
        return None
    rooms = {k:v for k,v in (profiles or {}).get("rooms", {}).items() if k in h.DANFOSS}
    publish(v2_observation=status("waiting", "En attente de la première collecte."))
    return Observer(root, options, rooms, publish)


class _Planner(AutonomousReplay):
    """Reuse the planner only. Never load a controller journal or enter dispatch."""

    def __init__(self, schedule, memory, profiles, secondary, inhibited):
        # The parent constructor checks for a pre-existing ledger. Even a
        # stale simulation ledger must never be treated as an active session.
        with TemporaryDirectory() as empty:
            super().__init__(empty, schedule, memory=memory, collective=True, secondary=secondary)
        self.single_icon_report = True
        self.path = self.backend = None
        self.profiles = profiles
        self.inhibited_boost_rooms = frozenset(inhibited)
        self.enabled = self.authorized = True  # evaluate the hypothetical policy
        self.data["offline_autonomy"] = True

    def store(self, **changes):
        self.data.update(changes)

    def step(self, *args, **kwargs):
        raise RuntimeError("observation only")

    def assess(self, rows, clean, now, cycles):
        self.explanation = {}
        self.circuit_cycles = cycles
        self.track_surplus(rows, now)
        self.inertia.observe(now, clean, self.profiles)
        self.observe_wilo_recovery(rows, now)
        self.last = self.plan(rows, clean, now)
        stamp, _ = h.modbus_proof(rows, now)
        if stamp is None or self.proof is None or stamp < self.proof:
            self.resumed = False
        elif stamp > self.proof:
            self.resumed = True
        self.proof = stamp
        self.morning.advance(self, rows, now, self.explanation.get("morning", {}))
        if self.morning.targets:
            self.reference.reset()
            self.circuit_history.clear()


def capture(now, raw, clean, cycles, schedule, house, cooling=()):
    """No coordinator reference, service token, or mutable live view crosses the queue."""
    ids = {*h.DANFOSS, *h.DANFOSS.values(), h.HOUSE_MODE, h.HOUSE_STATE, schedule,
           hydraulic.D, hydraulic.R, h.DEPART, h.PROOF, h.DAY, h.NIGHT, h.FLOW, h.FLOW_PROOF, "sun.sun", "select.zone_c_mode"}
    filtered = {eid:v for eid,v in raw.items()
                if eid in ids or eid.startswith(h.WILO)}
    clean_ids = {*ids, *cooling, weather_forecast.ENTITY, inertia.WX, "sensor.ext_temp",
                 "sensor.zone_c_departure_temp", "binary_sensor.zone_c_pump", "weather.forecast_maison"}
    cache = {eid:clean[eid] for eid in clean_ids if eid in clean}
    day = house.data.get("circuit_c", {}).get("day", {})
    trial = house.supervised_trial_status()
    phase = house.data.get("phase")
    live = dict(phase=phase, reason=house.last.get("reason"), permit=trial.get("state"),
                busy=bool(phase != "idle" or house.data.get("order") or house.stop_c
                          or house.unresolved_incidents() or house.alternative_pilot_enabled
                          or day.get("retained_comfort") or house.data.get("circuit_request")
                          or (house.data.get("circuit_operator") or {}).get("gate")
                          or house.data.get("reason") == "journal_illisible_preserve"),
                validated=day.get("validated"))
    return deepcopy((now, filtered, cache, [c for c in cycles if now-21600 <= c["start"] < c["next_start"] <= now], live))


def live_label(live):
    if live["busy"]:
        return "Régulation en cours ou suspendue"
    if live["permit"] == "expired":
        return "Autorisation expirée"
    if live["permit"] == "disarmed":
        return "Essai supervisé désarmé"
    if live["permit"] == "armed":
        return "Essai supervisé en attente"
    return str(live["reason"] or "État inconnu").replace("_", " ")[:100]


def describe(lever, reason, target, info, missing):
    if lever == "morning":
        return "Anticipation du créneau du matin proposée en simulation."
    if lever == "danfoss":
        return "Correction locale envisagée pour un déficit persistant."
    if lever == "circuit_c":
        if target == 22.5:
            return "Confort et cycles compatibles avec un essai à 22,5 °C."
        return "Déficit collectif confirmé, hausse à évaluer."
    if reason == "priorite_ecs_ou_etat_inconnu":
        return "La priorité sanitaire doit être levée et confirmée."
    if reason == "variation_icon_a_confirmer":
        return "Variation Icon inhabituelle. Attente de relevés stables sur six minutes."
    if reason == "nouveau_releve_icon_attendu":
        return "Un relevé Icon publié après l’interruption est nécessaire."
    if missing:
        return ("Une pièce attend un relevé récent." if len(missing) == 1
                else f"{len(missing)} pièces attendent un relevé récent.")
    if info.get("fresh_remaining_s"):
        return "Mesures revenues, requalification du confort en cours."
    if info.get("observation_remaining_s"):
        return "La durée de confort observée est encore insuffisante."
    if info.get("cycles", 0) < info.get("cycles_required", 0):
        return "Il manque des cycles de chauffe complets et comparables."
    return {
        "energie_defavorable_dans_un_contexte_comparable": "Le dernier essai comparable était défavorable. Une nouvelle baisse doit attendre.",
        "requalification_icon": "La sonde Icon doit confirmer le retour de mesures stables.",
        "attente_mesures_renouvelees": "Relance du matin en pause. Les mesures doivent se renouveler.",
        "lecture_diematic_a_confirmer": "Une nouvelle lecture Diematic doit confirmer la consigne.",
        "autre_piece_sous_la_cible": "Au moins une pièce reste sous sa cible.",
        "deficit_source_ambiante_interdit_la_baisse": "Le salon TV est sous sa cible.",
        "remontee_programmee_a_preserver": "La remontée programmée doit être préservée.",
        "stabilite_ou_marge_collective_non_etablie": "La stabilité du confort reste à vérifier.",
        "rapports_independants_des_pieces_insuffisants": "Les publications distinctes sont insuffisantes.",
        "debit_faible_persistant_verifier_distribution": "Débit faible persistant, distribution à vérifier.",
        "preuve_hydraulique_incomplete": "La circulation manque de mesures fiables.",
        "deficit_collectif_depart_bas_verifier_marge_c": "Déficit collectif et départ bas, marge à vérifier.",
        "requalification_hydraulique_requise": "La circulation doit être confirmée à nouveau.",
    }.get(reason, "Évaluation en attente. " + reason.replace("_", " ").capitalize() + ".")


class Comparison:
    def __init__(self, root, schedule, profiles, secondary=(), inhibited=()):
        directory = Path(root) / "v2_observation"
        directory.mkdir(exist_ok=True)
        self.memory = TrialMemory(directory / "comparison.sqlite3")
        self.db = self.memory.db
        self.args = (schedule, self.memory, profiles, secondary, inhibited)
        self.engine = self.resume = None
        self.last = None
        try:
            self.db.execute("CREATE TABLE IF NOT EXISTS polls(at REAL PRIMARY KEY, summary TEXT NOT NULL)")
            self.db.execute("CREATE TABLE IF NOT EXISTS changes(at REAL PRIMARY KEY, detail TEXT NOT NULL)")
            self.db.execute("""CREATE TABLE IF NOT EXISTS morning_slots (
                            eid TEXT, deadline REAL, PRIMARY KEY(eid,deadline))""")
            self.log = MorningLog(self.db)
        except Exception:
            self.close()
            raise

    def close(self):
        self.memory.close()

    def interrupt(self):
        # Drop all unfinished leases and working state. Only the day baseline
        # can survive, subject to fresh Icon pairing and context checks.
        self.log.interrupt()
        if self.engine is not None:
            self.engine.reference.interrupted = True
            self.resume = self.engine.reference
            self.engine = None

    def transitions(self, view):
        now = view["at"]
        detail = {k:view.get(k) for k in ("state","observed_c","proposal","message","live_permit","missing")}
        self.db.execute("DELETE FROM changes WHERE at < ?", (now-14*86400,))
        recent = [dict(json.loads(row), at=at) for at,row in self.db.execute(
            "SELECT at,detail FROM changes WHERE at <= ? ORDER BY at DESC LIMIT 6", (now,))]
        if not recent or any(recent[0].get(k) != v for k,v in detail.items()):
            self.db.execute("INSERT OR REPLACE INTO changes VALUES (?,?)",
                            (now, json.dumps(detail, ensure_ascii=False, allow_nan=False)))
            recent.insert(0, dict(detail, at=now))
        return recent[:6]

    def observe(self, now, rows, clean, cycles, live):
        stamp, proof = h.modbus_proof(rows, now)
        setting = h.n((proof or {}).get("zone_c_day"))
        observed = setting if (stamp is not None and stamp <= now and not proof.get("restored")
                               and not h.a(rows.get(h.DAY, {})).get("restored")
                               and setting == h.setpoint(rows.get(h.DAY, {}),h.DAY)) else None
        self.memory.record(live.get("validated"), now)
        if live["busy"] or (self.last is not None and not 0 < now-self.last <= 360):
            self.engine = self.resume = None
            self.log.interrupt()
        elif self.last is not None and now-self.last > 90:
            self.interrupt()
        if live["busy"]:
            view = status("blocked", "La V2 attend la fin de l’intervention ou de la suspension.")
        else:
            if self.engine is None:
                self.engine = _Planner(*self.args)
                if self.resume is not None:
                    self.engine.reference, self.resume = self.resume, None
                    self.engine.publications.floor = dict.fromkeys(h.DANFOSS, self.last)
                    self.engine.circuit_ambient_floor = self.last
                # Record used slots, never restart an interrupted virtual target.
                seen = [dict(eid=eid, until=deadline, reason="interruption", assessment="non_concluant")
                        for eid,deadline in self.db.execute(
                            "SELECT eid,deadline FROM morning_slots WHERE deadline > ?", (now,))]
                self.engine.store(morning_replay=dict(active={}, events=seen))
            engine = self.engine
            engine.morning.history = self.log.observe(rows, clean, now)
            engine.assess(rows, clean, now, cycles)
            view = self.summary(engine, observed)
        self.last = now
        view.update(at=now, observed_c=observed, live_reason=live_label(live),
                    live_phase=live["phase"], live_permit=live["permit"])
        with self.db:
            if self.engine:
                leases = self.engine.data.get("morning_replay", {}).get("active", {})
                self.db.executemany("INSERT OR IGNORE INTO morning_slots VALUES (?,?)",
                                    [(eid,v["until"]) for eid,v in leases.items()])
            self.db.execute("DELETE FROM morning_slots WHERE deadline <= ?", (now,))
            self.db.execute("INSERT OR REPLACE INTO polls VALUES (?,?)",
                            (now, json.dumps(view, ensure_ascii=False, allow_nan=False)))
            self.db.execute("DELETE FROM polls WHERE at < ?", (now-14*86400,))
            view["changes"] = self.transitions(view)
        return view

    @staticmethod
    def summary(engine, observed):
        info = engine.explanation
        choice = info["coordination"]
        order = engine.last.get("order") or {}
        room, lever, target = choice.get("room"), choice["lever"], choice.get("target")
        reason = choice["reason"]
        missing = [eid for eid,v in info["publications"].items() if v["issue"]]
        virtual = engine.morning.targets if engine.resumed and observed is not None else {}
        if engine.morning.targets:
            room, target = next(iter(engine.morning.targets.items()))
            lever, reason = "morning", "anticipation_virtuelle"
        elif lever == "morning":
            paused = next((v for v in info.get("morning", {}).values() if v.get("status") == "pause"), None)
            lever, reason = "hold", paused["cause"] if paused else "fin_anticipation"
        elif (not order and lever == "hold" and info.get("reason") and engine.last.get("circuit")
              and reason == (engine.last.get("adaptive_circuit") or {}).get("reason")):
            reason = info["reason"]
        if target is not None and (not engine.resumed or observed is None):
            room, lever, target, reason = None, "hold", None, "lecture_diematic_a_confirmer"
        evidence = {k:info[k] for k in ("observed_s","unknown_s","fresh_remaining_s","gaps",
                    "cycles","cycles_required","observation_remaining_s","previous_energy","previous_reason",
                    "previous_at","retry_remaining_s") if k in info}
        deficits = {eid:{"measured":z["t"], "target":z["target"]}
                    for eid,z in engine.last["zones"].items() if z["gap"] > 0 and eid not in missing}
        deciding = (target is not None or lever in ("diagnostic_c", "diagnostic_wilo")
                    or reason in ("autre_piece_sous_la_cible", "deficit_source_ambiante_interdit_la_baisse",
                                  "remontee_programmee_a_preserver", "energie_defavorable_dans_un_contexte_comparable"))
        return status("observing" if deciding else "waiting",
                      describe(lever, reason, target, info, missing),
                      proposal=dict(lever=lever, target=target, room=room, reason=reason),
                      evidence=evidence, deficits=deficits, missing=missing, publications=info["publications"],
                      stable_idle=choice.get("stable_idle", []), excess_veto=choice.get("excess_veto", []),
                      morning=info.get("morning", {}), virtual_targets=virtual,
                      morning_results=[e for e in engine.morning.events if e.get("ended") and
                                       engine.morning.last_poll - e["ended"] < 3600][-12:])


class Observer:
    """Single bounded queue. No observation failure can reach the control loop."""
    def __init__(self, root, options, profiles, publish):
        self.publish = publish
        self.schedule = options["circuit_c_schedule"]
        self.cooling = {eid for p in profiles.values() for eid in p.get("air_conditioners", [])}
        self.args = (root, self.schedule, deepcopy(profiles),
                     options.get("v2_secondary_rooms", []), options.get("inhibited_boost_rooms", []))
        self.pending = Queue(maxsize=1)
        self.closed = threading.Event()
        self.lock = threading.Lock()
        self.generation = 0
        self.worker = threading.Thread(target=self.run, name="v2-observation", daemon=True)
        self.worker.start()

    def submit(self, now, raw, clean, cycles, house, valid):
        if not valid:
            self.fail()
            return
        try:
            item = capture(now, raw, clean, cycles, self.schedule, house, self.cooling)
            self.pending.put_nowait((self.generation, item))
        except Exception:
            self.fail()

    def fail(self):
        # A late result must never replace a more recent failed acquisition.
        with self.lock:
            self.generation += 1
            self.publish(v2_observation=unavailable())
        try:
            self.pending.get_nowait()
        except Empty:
            pass

    def close(self):
        if self.closed.is_set():
            return
        self.closed.set()
        try:
            self.pending.put_nowait(None)
        except Full:
            pass
        if self.worker.is_alive():
            self.worker.join(timeout=2)

    def run(self):
        comparison = generation = None
        try:
            while True:
                queued = self.pending.get()
                if queued is None:
                    return
                current, item = queued
                try:
                    if comparison is None:
                        comparison = Comparison(*self.args)
                    elif generation != current:
                        comparison.interrupt()
                    generation = current
                    view = comparison.observe(*item)
                except Exception:
                    view = unavailable()
                    if comparison:
                        comparison.close()
                        comparison = None
                with self.lock:
                    if self.generation == current:
                        self.publish(v2_observation=view)
                if self.closed.is_set() and self.pending.empty():
                    return
        finally:
            if comparison:
                comparison.close()
