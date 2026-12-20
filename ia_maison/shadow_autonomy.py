"""Offline-only coordinator. No network backend or Home Assistant entry point."""
from collections import deque
from pathlib import Path

import circuit_c
import inertia
from uuid import uuid4
from shadow_coordination import Coordination
from shadow_pump import PumpReplay
from shadow_reports import Publications
from shadow_morning import Morning
from shadow_schedule import emitter_profiles, outlook
import house_control as h
from circuit_shadow import Reference


class SimulatedBridge:
    def __init__(self, collective=False):
        self.collective = collective
        self.commands = []

    def clear(self):
        return True

    def write(self, eid, target, baseline):
        if eid not in h.DANFOSS or target not in (baseline, round(baseline+.5, 1)) or not 5 <= target <= 24:
            raise ValueError("outside replay bounds")
        receipt = uuid4().hex
        self.commands.append(dict(eid=eid, target=target, baseline=baseline, id=receipt))
        return {eid: receipt}

    def read_confirmation(self, eid):
        # The next independent snapshot must confirm both context and value.
        return {}

    def danfoss_history(self, eid, start, end):
        return None

    def write_circuit(self, topic, payload):
        pairs = {(230, 225), (225, 230), (235, 230)}
        if self.collective:
            pairs.add((230, 235))
        if (payload["regime"] != "day" or
                (payload["before"], payload["target"]) not in pairs):
            raise ValueError("outside replay bounds")
        self.commands.append(dict(payload))


class AutonomousReplay(h.Coordinator):
    """Use a dedicated simulation ledger, never an installed trial permission."""

    def __init__(self, directory, schedule, *, memory=None, inventory=None, collective=False, pump=False,
                 secondary=(), mornings=None):
        self.morning = Morning(mornings or {})
        self.secondary = frozenset(secondary)
        if not self.secondary.issubset(set(h.DANFOSS) - {h.SALON}):
            raise ValueError("zone secondaire inconnue ou source principale")
        self.surplus_history = {eid: deque(maxlen=400) for eid in self.secondary}
        self.publications = Publications()
        self.pump = PumpReplay() if pump is True else None
        self.collective = collective is True
        self.profiles = emitter_profiles(inventory) if inventory is not None else {}
        self.inertia = inertia.Inertia()
        self.outlook = {}
        self.protected = {}
        config = circuit_c.Settings(minimum=22.5, maximum=23.5 if self.collective else 23., schedule=schedule)
        super().__init__(Path(directory) / "offline-autonomy.json", SimulatedBridge(self.collective),
                         enabled=False, adaptive_c=config, valeric_danfoss=True,
                         circuit_c_ambient_sources={h.SALON: h.SALON})
        self.reference = Reference(memory=memory)
        self.coordination = Coordination()
        self.refresh_mode()
        self.explanation = {}
        self.baseline_gaps = ()

    def idle_reading(self, rows, eid, now):
        row = h.fresh(rows, eid, now, circuit_c.COMFORT_WINDOW)
        attrs = h.a(row)
        at = h.stamp(row.get("last_reported"))
        temp = h.n(attrs.get("current_temperature"))
        goal = h.n(attrs.get("temperature"))
        plan = h.danfoss_schedule(rows, eid, now)
        if (not plan or plan[1] != goal or not self.collective or not self.authorized or at is None or not 0 <= now-at <= 900
                or attrs.get("restored") or attrs.get("temperature_unit", "°C") != "°C"
                or row.get("state") != "auto" or attrs.get("room_state") != "Normal"
                or h.state(rows, h.DANFOSS[eid]) != "schedule" or attrs.get("hvac_action") != "idle"
                or (row.get("context") or {}).get("user_id")
                or self.profiles.get(eid, {}).get("manual_emitters")
                or goal is None or temp is None or not 16 <= goal <= 19 or not goal < temp <= 20):
            return None
        return at, goal, temp

    def track_surplus(self, rows, now):
        for eid, history in self.surplus_history.items():
            value = self.idle_reading(rows, eid, now)
            if value is None:
                history.clear()
                continue
            if history:
                last, at, goal, temp = history[-1]
                if (not 0 < now-last <= 90 or value[0] < at or value[1] != goal
                        or value[0] == at and value[2] != temp):
                    history.clear()
            history.append((now, *value))
            while len(history) > 1 and history[1][0] <= now-900:
                history.popleft()

    def rooms_for_circuit(self, rows, now, probe):
        rooms, missing = super().rooms_for_circuit(rows, now, probe)
        order = self.data.get("order") or {}
        for eid, status in self.publications.check(rows, now, False).items():
            if status["issue"] and eid in rooms:
                del rooms[eid]
                missing.append(eid)
        for eid, history in self.surplus_history.items():
            room = rooms.get(eid)
            if not room or room["gap"] >= -.35:
                continue
            if order.get("want") == 23.5 and (order.get("gaps") or {}).get(eid, 0) < -.35:
                room["stable_idle_surplus"] = False
            value = self.idle_reading(rows, eid, now)
            if (not value or not history or history[0][0] > now-900
                    or history[-1][0] != now or history[-1][1:] != value
                    or len({at for _, at, _, _ in history if at >= now-900}) < 2
                    or value[2] > min(v[3] for v in history)+.100001):
                continue
            if order.get("want") == 23.5:
                initial = (order.get("gaps") or {}).get(eid)
                if initial is None or initial >= -.35 or room["gap"] < initial-.100001:
                    continue
            room["stable_idle_surplus"] = True
        return rooms, missing

    def refresh_mode(self):
        day = self.data.get("circuit_c", {}).get("day", {})
        self.authorized = self.data.get("offline_autonomy") is True and not self.supervised_trial_locked
        returning = (self.data.get("phase") in ("pending", "active", "returning")
                     or bool(day.get("retained_comfort")))
        self.enabled = self.authorized or returning

    def deactivate(self, now):
        data = self.data.get("circuit_c", {})
        day = data.get("day", {})
        guard = day.get("retained_comfort")
        changes = {}
        if guard:
            guard = dict(guard, return_reason="arret_simulation")
            changes["circuit_c"] = dict(data, day=dict(day, retained_comfort=guard))
        self.mark(now, "arret_simulation", offline_autonomy=False, **changes)
        self.refresh_mode()
        self.reference.reset()

    def activate(self, now):
        if (self.supervised_trial_locked or self.data.get("phase") != "idle"
                or self.data.get("reason") == "journal_illisible_preserve" or self.data.get("order")):
            raise ValueError("incompatible replay ledger")
        self.mark(now, "activation_autonome_simulee", offline_autonomy=True)
        self.refresh_mode()
        self.reference.reset()

    def plan(self, rows, clean, now, *, record=True):
        clocks = self.publications.check(rows, now, record)
        issues = {eid:item["issue"] for eid,item in clocks.items() if item["issue"]}
        report = super().plan(rows, clean, now, record=record)
        rates = self.inertia.report() if h.sunlight(report.get("weather", {})) == "nuit" else {}
        predictions = outlook(rows, now, self.profiles, night_rates=rates)
        forecasts = self.morning.forecast(rows, predictions, clocks, now, record, clean=clean)
        protected = {eid: item for eid, item in predictions.items() if item["protect"]}
        if record:
            self.outlook, self.protected = predictions, protected
            self.explanation["upcoming"] = protected
            self.explanation["morning"] = forecasts
            self.explanation["publications"] = clocks
        order = report.get("order") or {}
        if protected and order.get("eid") == h.DAY and order.get("want") == 22.5 and not order.get("energy_return"):
            report.update(order=None, reason="remontee_programmee_a_preserver")
            report["adaptive_circuit"]["reason"] = report["reason"]
            self.explanation.update(reason=report["reason"], candidate=None)
        selection = self.coordination.choose(self, rows, report, now, record)
        if self.secondary and self.collective:
            rooms, missing = self.rooms_for_circuit(rows, now, report["salon_probe"])
            selection["stable_idle"] = sorted(e for e,r in rooms.items() if r.get("stable_idle_surplus"))
            selection["excess_veto"] = sorted(e for e,r in rooms.items() if circuit_c.blocks_raise(r, .35))
            if missing and order.get("want") == 23.5:
                selection.update(lever="hold", reason="couverture_collective_incomplete", allow=False, target=None)
        if issues and self.data.get("phase") == "idle" and not order.get("energy_return"):
            selection["report_issues"] = issues
            if order.get("eid") in issues or order.get("eid") == h.DAY:
                selection.update(lever="hold", reason="publication_danfoss_non_confirmee",
                                 allow=False, target=None)
        if self.data.get("morning_replay", {}).get("active") and not order.get("energy_return"):
            selection.update(lever="morning", reason="anticipation_en_cours", allow=False, target=None)
        pump_phase = self.data.get("pump_experiment", {}).get("phase")
        if pump_phase in ("trial", "returning", "uncertain") and not order.get("energy_return"):
            selection.update(lever="wilo", reason="verification_palier_wilo", allow=False, target=None)
        if record:
            self.explanation["coordination"] = selection
        elif not selection["allow"]:
            self.explanation["recheck_reason"] = selection["reason"]
        if not selection["allow"] and report.get("order"):
            report.update(order=None, duty="aucune", reason=selection["reason"])
        return report

    def hold_publication_gap(self, rows, report, before, now):
        """Keep valid evidence only while the same heating context is observed."""
        ref = self.reference
        status = report["adaptive_circuit"]
        reason = status["reason"]
        if (not ref.samples or not self.authorized or self.stop_c or self.data["phase"] != "idle"
                or before.get("order") or before.get("reason") == "boosts_locaux_suspendus"
                or self.flow_ready is None or self.wilo_hydraulic_pending or self.unresolved_incidents()):
            return False
        issues = {eid:item["issue"] for eid,item in self.publications.check(rows, now, False).items()
                  if item["issue"]}
        waiting_pair = (reason == "deux_rapports_ambiants_attendus" and not issues
                        and self.salon_icon_mode and self.circuit_ambient_history)
        if not waiting_pair:
            if (not issues or ref.icon_wait or not 0 < now-ref.samples[-1][0] <= ref.max_break
                    or set(issues.values()) - {"missing_or_invalid_last_reported", "stale_report",
                                               "awaiting_new_report"}
                    or set(status.get("rooms_missing", ())) - issues.keys()
                    or reason not in ("attente_reference_confort_eau_et_cycles",
                                      "couverture_pieces_ou_fin_du_regime", "source_ambiante_indisponible",
                                      "reference_de_circuit_a_reconstituer", "couverture_des_pieces_incomplete",
                                      "nouveau_releve_icon_attendu", "deux_rapports_ambiants_attendus")):
                return False
        prior = ref.samples[-1]
        water, _ = h.circuit_observation(rows, report, self.adaptive_c, now)
        if (not water or water["bridge"]["state"] != "ready"
                or (water["current"], water["owner"], water["bridge"]["gate"]) != prior[1][:3]
                or abs(water["outside"]-ref.samples[0][2]) > 2):
            return False
        goals = {}
        for eid, room in prior[3].items():
            row = rows.get(eid, {})
            plan = h.danfoss_schedule(rows, eid, now)
            if (not plan or plan[1] != room["target"] or h.setpoint(row, eid) != room["target"]
                    or (row.get("context") or {}).get("user_id")
                    or h.a(row).get("temperature_unit", "°C") != "°C"):
                return False
            goals[eid] = plan[1]
        context = circuit_c.context(water, goals, self.adaptive_c, rooms=prior[3])
        if not circuit_c.comparable(dict(prior[1][3], outside=prior[2]), context):
            return False
        return not waiting_pair or ref.wait_for_icon_pair(now, self.circuit_ambient_history[0][0])

    def plan_circuit(self, rows, report, now, record, *, return_only=False):
        before = dict(report)
        super().plan_circuit(rows, report, now, record, return_only=return_only)
        if return_only or (report.get("order") or {}).get("energy_return"):
            return
        if not record:
            # Final read is the native coordinator's own check against the
            # original baseline. It cannot append or qualify another sample.
            return
        if self.hold_publication_gap(rows, report, before, now):
            self.reference.interrupted = True
            self.explanation = dict(candidate=None,
                                    reason=("requalification_icon" if self.reference.icon_wait
                                            else "publication_danfoss_absente"),
                                    unknown_s=now-self.reference.samples[-1][0])
            if (report.get("order") or {}).get("eid") == h.DAY:
                report.update(order=None, reason=self.explanation["reason"])
            return
        self.explanation = self.reference.compare(
            self, rows, before, now, collective=self.collective, planner_reason=report["adaptive_circuit"]["reason"])
        order = report.get("order") or {}
        if (self.collective and order.get("eid") == h.DAY and order.get("before") == 23.5
                and order.get("want") == 23 and order.get("regime") == "day"):
            self.explanation.update(candidate=23, reason=report["reason"])
            return
        if self.explanation["candidate"] is None:
            if (report.get("order") or {}).get("eid") == h.DAY:
                report.update(order=None, reason=self.explanation["reason"])
            return
        self.baseline_gaps = tuple(self.reference.holes)
        self.circuit_history = deque(self.reference.samples, maxlen=400)
        self.circuit_cycles = self.filtered_cycles(self.circuit_cycles)
        report.clear()
        report.update(before)
        super().plan_circuit(rows, report, now, False)

    def check_retained_circuit(self, rows, now, reread, *, can_dispatch=True):
        records = self.data.get("circuit_c", {})
        day = records.get("day", {})
        guard = day.get("retained_comfort")
        if self.protected and guard and not guard.get("return_reason"):
            guard = dict(guard, return_reason="remontee_programmee_a_preserver")
            self.store(circuit_c=dict(records, day=dict(day, retained_comfort=guard)))
        return super().check_retained_circuit(rows, now, reread, can_dispatch=can_dispatch)

    def independent_local_allowed(self, rows, eid, now, required=()):
        # Loss of authority makes an owned local correction due for return.
        return self.authorized and super().independent_local_allowed(rows, eid, now, required)

    def advance_circuit(self, rows, now, reread):
        order = self.data.get("order") or {}
        if (self.protected and self.data.get("phase") == "active"
                and order.get("before") == 23 and order.get("want") == 22.5):
            self.circuit_trial = None
            self.restore_circuit(order, self.data["circuit_command"],
                                 "remontee_programmee_a_preserver", now, rows, reread)
            return
        super().advance_circuit(rows, now, reread)

    def filtered_cycles(self, cycles):
        return [c for c in cycles if not any(c["start"] < end and c["next_start"] > start
                                             for start, end in self.baseline_gaps)]

    def step(self, rows, clean, now, reread=None, *, cycles=(), pump_level=None):
        self.explanation = {}
        self.track_surplus(rows, now)
        previous_count = len(self.backend.commands)
        self.inertia.observe(now, clean, self.profiles)
        # Do not let the next poll reintroduce a disqualified cycle on confirmation.
        if self.data.get("phase") in ("pending", "active"):
            cycles = self.filtered_cycles(cycles)
        if not self.authorized:
            # The native coordinator still owns verification and safe return.
            self.circuit_trial = None
        result = super().step(rows, clean, now, reread, cycles=cycles)
        self.refresh_mode()
        if (self.morning.history or self.data.get("morning_replay", {}).get("active")) and not self.error:
            self.morning.advance(self, rows, now, self.explanation.get("morning", {}))
            self.explanation["virtual_targets"] = self.morning.targets
            if self.morning.targets:
                self.reference.reset()
                self.circuit_history.clear()
        state = self.data.get("pump_experiment", {})
        if ((self.pump or state.get("phase") in ("trial", "returning"))
                and not self.error and self.data.get("reason") != "journal_illisible_preserve"):
            if self.pump is None:
                self.pump = PumpReplay()
            result_pump = self.pump.observe(self, rows, now, pump_level)
            self.explanation["pump"] = result_pump
            if result_pump != state:
                self.store(pump_experiment=result_pump)
                if result_pump["phase"] in ("trial", "returning", "uncertain", "closed"):
                    self.reference.reset()
                    if result_pump["phase"] != "trial":
                        self.circuit_history.clear()
        decision = self.explanation.get("coordination")
        if decision and not self.error and self.data.get("reason") != "journal_illisible_preserve":
            sent = len(self.backend.commands) > previous_count
            decision.update(phase=self.data["phase"], sent=sent,
                            blocker=self.explanation.get("recheck_reason") or self.last.get("dispatch_blocker"))
            if sent:
                cmd = self.backend.commands[-1]
                decision["sent_to"] = cmd.get("eid", h.DAY)
                decision["sent_target_c"] = cmd["target"] if "eid" in cmd else cmd["target"]/10
            records = self.data.get("offline_decisions", [])
            keys = ("lever", "reason", "phase", "sent", "room", "target", "blocker", "demand_rooms",
                    "stable_idle", "excess_veto", "report_issues")
            if sent or not records or any(records[-1].get(k) != decision.get(k) for k in keys):
                self.store(offline_decisions=(records + [dict(decision, at=now)])[-120:])
        if self.reference.memory is not None:
            day = self.data.get("circuit_c", {}).get("day", {})
            self.reference.memory.record(day.get("validated"), now)
        return result
