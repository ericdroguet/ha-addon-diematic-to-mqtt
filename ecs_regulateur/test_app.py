import io
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import app
from red_priority import PROOF as DIEMATIC_PROOF

class NetatmoTest(unittest.TestCase):
    def setUp(self):
        app.last_uncertain = False

    @patch("app.api")
    @patch("app.call")
    @patch("app.get")
    def test_unknown_no_cloud(self, get, call, api):
        get.return_value = "unavailable"
        self.assertFalse(app.cut())
        self.assertFalse(app.cut())
        call.assert_not_called()
        self.assertEqual(api.call_count, 1)

    @patch("app.api")
    @patch("app.call")
    @patch("app.get")
    def test_off_no_cloud(self, get, call, api):
        get.return_value = "off"
        get.side_effect = lambda e: "idle" if e == app.TIMER else "off"
        self.assertTrue(app.cut())
        call.assert_not_called()

    @patch("app.api")
    @patch("app.call")
    @patch("app.get")
    def test_shared_limiter(self, get, call, api):
        values = {app.SW: "on", app.CUT_SCRIPT: "off", app.CUT_PAUSE: "idle"}
        get.side_effect = values.__getitem__
        self.assertFalse(app.cut())
        call.assert_called_once_with("script/turn_on", app.CUT_SCRIPT)
        values[app.CUT_PAUSE] = "active"
        self.assertFalse(app.cut())
        self.assertEqual(call.call_count, 1)

    @patch("app.get")
    def test_confirm_start_only_reads(self, get):
        states = {app.TIMER: "active", app.ENABLE: "on", app.GUARD: "on",
                  app.PUMP: "off", app.BOOST: "off", app.FAULT: "off",
                  app.CUT_SCRIPT: "off", app.CUT_PAUSE: "idle", app.TEMP: "51",
                  app.COLOR: "blanc", app.PERIOD: "hp", app.SW: "on"}
        get.side_effect = states.__getitem__
        self.assertTrue(app.confirm_start())
        states[app.PUMP] = "on"
        self.assertFalse(app.confirm_start())


class SimulatedCore:
    power = "sensor.chauffe_eau_puissance"

    def __init__(self):
        self.paris = ZoneInfo("Europe/Paris")
        self.now = datetime(2026, 12, 3, 14, tzinfo=self.paris).timestamp()
        self.states = {
            app.ENABLE: "on", app.TIMER: "idle", app.GUARD: "on",
            app.CUT_SCRIPT: "off", app.CUT_PAUSE: "idle", app.SW: "off",
            self.power: "0", app.DAY: "50", app.NIGHT: "50", app.TEMP: "52",
            app.PUMP: "off", app.COLOR: "blanc", app.PERIOD: "hp",
            app.AUTO: "on", app.SEASON: "Hiver - Mixte", app.BOOST: "off",
            app.FAULT: "off", **dict.fromkeys(app.OLD, "off"),
        }
        self.commands = []
        self.reads = []
        self.confirmation_reads = 0
        self.cached_stamp = self.stamp(-600)
        self.updated = self.stamp(-900)
        self.live = {
            name: {"state": state, "last_reported": self.stamp(-30), "last_updated": self.updated}
            for name, state in (("contactor", "off"), ("power", "0"))
        }
        self.template_delay = 0
        self.template_error = None
        self.acknowledge_on = True
        self.after_timer = lambda: None
        self.diematic_proof = None
        self.publish_error = None

    def stamp(self, offset):
        return datetime.fromtimestamp(self.now + offset, ZoneInfo("UTC")).isoformat()

    def records(self):
        records = {entity: {"entity_id": entity, "state": state} for entity, state in self.states.items()}
        for entity in (app.SW, self.power):
            records[entity]["last_reported"] = self.cached_stamp
            records[entity]["last_updated"] = self.updated
        local = datetime.fromtimestamp(self.now, self.paris)
        clock = "sensor.heater_datetime"
        records[clock] = {"entity_id": clock, "state": local.strftime("%d/%m/%Y %H:%M"),
                          "last_reported": self.stamp(-5)}
        records[app.COLOR]["attributes"] = {"officielle": True, "date": local.date().isoformat()}
        if self.diematic_proof is not None:
            proof = self.diematic_proof()
            records[DIEMATIC_PROOF] = {"entity_id": DIEMATIC_PROOF, "state": str(proof["read_at"]),
                                       "attributes": proof}
        return records

    def urlopen(self, request, timeout):
        path = request.full_url.removeprefix(app.BASE)
        if path == "/states":
            result = list(self.records().values())
        elif path.startswith("/states/"):
            entity = path.removeprefix("/states/")
            result = self.records()[entity]
            if entity == app.SW and result["state"] == "on" and not app.STOP:
                self.confirmation_reads += 1
        elif path == "/template":
            self.reads.append(json.loads(request.data)["template"])
            self.now += self.template_delay
            if self.template_error:
                raise self.template_error
            result = self.live
        elif path.startswith("/services/"):
            data = json.loads(request.data)
            self.commands.append((path, data))
            if path == "/services/timer/start":
                self.states[app.TIMER] = "active"
                self.after_timer()
            elif path == "/services/timer/cancel":
                self.states[app.TIMER] = "idle"
            elif path == "/services/switch/turn_on" and self.acknowledge_on:
                self.states[app.SW] = "on"
            elif path == "/services/number/set_value":
                self.states[data["entity_id"]] = str(data["value"])
            elif path == "/services/mqtt/publish" and self.publish_error:
                raise self.publish_error
            result = []
        else:
            raise AssertionError(path)
        return io.BytesIO(json.dumps(result).encode())


class MainLoopTest(unittest.TestCase):
    def run_loop(self, core, *, loops=1, pause=0, budget=None, red=False, red_record=None):
        commands = []

        def sleep(seconds):
            core.now += seconds
            if seconds == 3 and not core.acknowledge_on:
                return  # Time spent polling local confirmation.
            self.assertEqual(seconds, 15)
            commands.append(core.commands[:])
            if len(commands) == loops:
                app.STOP = True

        clock = SimpleNamespace(time=lambda: core.now, monotonic=lambda: core.now, sleep=sleep)
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            (data / "options.json").write_text(json.dumps({
                "fuel_target": 50, "electric_target": 55, "electric_max_minutes": 120,
                "rearm_below": 48, "poll_seconds": 15,
                "red_peak_priority": red,
            }))
            (data / "heat_budget.json").write_text(json.dumps(budget or {}))
            if red_record is not None:
                (data / "red_priority.json").write_text(json.dumps(red_record))
            if pause:
                (data / "netatmo_pause.json").write_text(json.dumps({"until": core.now + pause}))
            with (patch.multiple(app, DATA=data, STOP=False, last_uncertain=False,
                                 time=clock, urlopen=core.urlopen),
                  patch("app.signal.signal"),
                  patch.dict(app.os.environ, {"SUPERVISOR_TOKEN": "synthetic"}),
                  self.assertLogs(app.LOG, "INFO") as logs):
                app.main()
            persisted = json.loads((data / "heat_budget.json").read_text())
            red_file = data / "red_priority.json"
            core.red_record = json.loads(red_file.read_text()) if red_file.exists() else None
        # Snapshot before the independent shutdown/cut path in main's finally block.
        return commands[-1], "\n".join(logs.output), persisted

    def red_core(self):
        core = SimulatedCore()
        core.now = datetime(2026, 12, 9, 21, 59, 15, tzinfo=core.paris).timestamp()
        for report in core.live.values():
            report["last_reported"] = core.stamp(-1)
        core.states.update({app.COLOR: "rouge", app.PUMP: "on", app.TEMP: "50",
                            app.DAY: "55", app.NIGHT: "55"})
        core.priority = 1
        core.bridge_state = "idle"
        core.proof_at = None
        core.proof_pump = None
        core.diematic_proof = lambda: {
            "read_at": int(core.now if core.proof_at is None else core.proof_at),
            "hot_water_pump": core.proof_pump or core.states[app.PUMP],
            "ecs_priority": core.priority,
            "ecs_priority_command_topic": "test/advanced/60/temporary/set",
            "ecs_priority_override": {"state": core.bridge_state, "ready": core.bridge_state == "idle",
                                      "gate": "a"*32, "value": core.priority},
        }
        return core

    def test_red_peak_sends_once_at_50_with_55_target_and_caps_at_offpeak(self):
        core = self.red_core()
        cutoff = core.now + 45
        core.states[app.TEMP] = "49.9"
        commands, _, _ = self.run_loop(core, red=True)
        self.assertEqual(commands, [])
        core.states[app.TEMP] = "50"
        commands, _, _ = self.run_loop(core, red=True, loops=2)
        self.assertEqual([path for path, _ in commands], ["/services/mqtt/publish"])
        payload = commands[0][1]
        self.assertFalse(payload["retain"])
        published = json.loads(payload["payload"])
        self.assertEqual(published["deadline"], cutoff)
        self.assertEqual(published["id"], core.red_record["id"])

    def test_red_request_is_not_replayed_when_publish_outcome_is_unknown(self):
        core = self.red_core()
        core.publish_error = TimeoutError("synthetic")
        self.run_loop(core, red=True)
        saved = core.red_record
        core.commands.clear()
        commands, _, _ = self.run_loop(core, red=True, red_record=saved)
        self.assertEqual(commands, [])

    def test_pump_report_ten_seconds_older_than_request_survives_restart(self):
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                core = self.red_core()
                core.now = datetime(2026, 12, 9, 21, 15, tzinfo=core.paris).timestamp()
                requested_at = core.now
                core.proof_at = requested_at-10
                commands, _, _ = self.run_loop(core, red=True)
                self.assertEqual([path for path, _ in commands], ["/services/mqtt/publish"])
                saved = core.red_record
                self.assertEqual(saved["issued_at"], requested_at)
                self.assertEqual(saved["on_at"], requested_at-10)
                self.assertEqual(saved["deadline"], requested_at+30*60)
                if legacy:
                    saved.pop("issued_at", None)

                core.now = datetime(2026, 12, 9, 22, 1, tzinfo=core.paris).timestamp()
                core.proof_at = None
                core.bridge_state = "restored"
                core.states.update({app.PERIOD: "hc", app.PUMP: "off", app.TEMP: "52"})
                core.commands.clear()
                commands, logs, _ = self.run_loop(core, red=True, red_record=saved)
                self.assertIn("attente_nouveau_soutirage_après_charge_rouge", logs)
                self.assertEqual([path for path, _ in commands], ["/services/number/set_value"]*2)
                self.assertIsNotNone(core.red_record["off_at"])
                self.assertEqual(core.red_record["deadline"], saved["deadline"])

                core.states.update({app.TEMP: "47", app.DAY: "50", app.NIGHT: "50"})
                core.commands.clear()
                _, _, budget = self.run_loop(core, red=True, red_record=core.red_record)
                self.assertIsNone(core.red_record)

                core.states.update({app.TEMP: "52", app.DAY: "50", app.NIGHT: "50"})
                for report in core.live.values():
                    report["last_reported"] = core.stamp(-1)
                core.commands.clear()
                commands, _, _ = self.run_loop(core, red=True, budget=budget)
                self.assertEqual([path for path, _ in commands],
                                 ["/services/timer/start", "/services/switch/turn_on"])

    def test_newer_on_report_does_not_extend_original_request_deadline(self):
        core = self.red_core()
        core.now = datetime(2026, 12, 9, 21, 15, tzinfo=core.paris).timestamp()
        self.run_loop(core, red=True, loops=2)
        saved = core.red_record
        self.assertGreater(saved["on_at"], saved["issued_at"])
        saved["deadline"] += 1

        core.now = datetime(2026, 12, 9, 22, 1, tzinfo=core.paris).timestamp()
        core.states.update({app.PERIOD: "hc", app.PUMP: "off", app.TEMP: "52"})
        core.bridge_state = "restored"
        core.commands.clear()
        _, logs, _ = self.run_loop(core, red=True, red_record=saved)
        self.assertIn("journal_dérogation_rouge_invalide", logs)

    def test_peak_to_offpeak_keeps_charge_until_fresh_off_and_avoids_same_cycle(self):
        core = self.red_core()
        start = core.now
        self.run_loop(core, red=True, loops=2)
        saved = core.red_record
        core.now = start+45
        core.states.update({app.PERIOD: "hc", app.TEMP: "52"})
        core.priority = 0
        core.bridge_state = "uncertain"
        core.commands.clear()
        commands, logs, _ = self.run_loop(core, red=True, red_record=saved)
        self.assertEqual([data["value"] for path, data in commands], [50, 50])
        self.assertIn('"phase": "red_incident"', logs)

        core.states[app.PUMP] = "off"
        core.priority = 1
        core.bridge_state = "restored"
        core.proof_at = start  # A late OFF older than the stored last ON.
        core.commands.clear()
        commands, _, _ = self.run_loop(core, red=True, red_record=core.red_record)
        self.assertTrue(all(path == "/services/number/set_value" and data["value"] == 50
                            for path, data in commands))
        self.assertIsNone(core.red_record["off_at"])

        core.proof_at = None
        core.commands.clear()
        commands, logs, _ = self.run_loop(core, red=True, red_record=core.red_record)
        self.assertEqual([data["value"] for path, data in commands], [50, 50])
        self.assertIn("attente_nouveau_soutirage_après_charge_rouge", logs)

        core.states.update({app.TEMP: "47", app.DAY: "50", app.NIGHT: "50"})
        core.commands.clear()
        _, _, budget = self.run_loop(core, red=True, red_record=core.red_record)
        self.assertIsNone(core.red_record)
        core.states.update({app.TEMP: "52", app.DAY: "50", app.NIGHT: "50"})
        core.commands.clear()
        commands, _, _ = self.run_loop(core, red=True, budget=budget)
        self.assertEqual([path for path, _ in commands], ["/services/timer/start", "/services/switch/turn_on"])

    def test_white_peak_does_not_request_a_priority_override(self):
        core = self.red_core()
        core.states[app.COLOR] = "blanc"
        commands, _, _ = self.run_loop(core, red=True)
        self.assertTrue(all(path == "/services/number/set_value" and data["value"] == 50
                            for path, data in commands))
        self.assertIsNone(core.red_record)

    def test_legacy_red_incident_exits_handoff_but_waits_for_relative_and_a_new_charge(self):
        core = self.red_core()
        start = core.now
        self.run_loop(core, red=True)
        legacy = core.red_record
        del legacy["deadline"]
        del legacy["issued_at"]
        core.now = start+90*60
        core.priority = 0
        core.bridge_state = "uncertain"
        core.states.update({app.PERIOD: "hc", app.PUMP: "off", app.TEMP: "52"})
        for _ in range(2):
            core.commands.clear()
            commands, logs, _ = self.run_loop(core, red=True, red_record=legacy)
            self.assertEqual([data["value"] for _, data in commands], [50, 50])
            self.assertIn('"phase": "red_incident"', logs)
            legacy = core.red_record
        core.priority = 2
        core.bridge_state = "external"
        core.commands.clear()
        _, logs, _ = self.run_loop(core, red=True, red_record=legacy)
        self.assertIn('"phase": "red_incident"', logs)

        core.priority = 1
        core.bridge_state = "relative_observed"
        core.commands.clear()
        commands, logs, _ = self.run_loop(core, red=True, red_record=core.red_record)
        self.assertEqual([data["value"] for _, data in commands], [50, 50])
        self.assertIn("attente_nouveau_soutirage_après_charge_rouge", logs)

        core.states[app.PUMP] = "on"
        core.commands.clear()
        _, logs, budget = self.run_loop(core, red=True, red_record=core.red_record)
        self.assertIsNone(core.red_record)
        self.assertIn('"phase": "fuel"', logs)
        core.states.update({app.PUMP: "off", app.DAY: "50", app.NIGHT: "50"})
        for report in core.live.values():
            report["last_reported"] = core.stamp(-1)
        core.commands.clear()
        commands, _, _ = self.run_loop(core, red=True, budget=budget)
        self.assertEqual([path for path, _ in commands], ["/services/timer/start", "/services/switch/turn_on"])

    def test_loss_of_relative_priority_during_electric_arming_blocks_contactor(self):
        core = self.red_core()
        core.now += 45
        core.states.update({app.PERIOD: "hc", app.PUMP: "off", app.TEMP: "52",
                            app.DAY: "50", app.NIGHT: "50"})

        def lose_priority():
            core.priority = 0
            core.bridge_state = "uncertain"

        core.after_timer = lose_priority
        commands, logs, _ = self.run_loop(core, red=True)
        self.assertEqual([path for path, _ in commands], ["/services/timer/start", "/services/timer/cancel"])
        self.assertIn("relecture_priorité_relative_ou_pompe_non_confirmée", logs)

    def test_red_peak_priority_is_off_by_default(self):
        core = self.red_core()
        commands, _, _ = self.run_loop(core)
        self.assertEqual(commands, [])
        self.assertIsNone(core.red_record)

    def test_completed_recharge_survives_expiry_and_restart(self):
        core = SimulatedCore()
        start = core.now
        active = {"started": start, "deadline": start + 7200}
        core.now = start + 600
        core.states.update({app.TEMP: "55", app.TIMER: "active"})
        commands, _, budget = self.run_loop(core, budget=active)
        self.assertIn(("/services/timer/cancel", {"entity_id": app.TIMER}), commands)
        self.assertEqual(budget["outcome"], "complete")
        core.now = start + 7260
        core.states[app.TEMP] = "53"
        core.commands.clear()
        commands, logs, persisted = self.run_loop(core, budget=budget)
        self.assertEqual([data["value"] for path, data in commands], [50, 50])
        self.assertIn('"phase": "complete"', logs)
        self.assertEqual(persisted["outcome"], "complete")
        core.commands.clear()
        core.states.update({app.DAY: "50", app.NIGHT: "50"})
        commands, logs, persisted = self.run_loop(core, budget=active)
        self.assertIn('"phase": "expired"', logs)
        self.assertEqual(persisted["outcome"], "expired")
        self.assertEqual([data["value"] for path, data in commands], [55, 55])

    def test_constant_off_and_zero_start_once_with_live_reports(self):
        core = SimulatedCore()
        commands, logs, budget = self.run_loop(core, loops=3)
        self.assertEqual(commands, [
            ("/services/timer/start", {"entity_id": app.TIMER, "duration": 7140}),
            ("/services/switch/turn_on", {"entity_id": app.SW}),
        ], logs)
        self.assertIn("Complément électrique autorisé", logs)
        self.assertEqual(budget["deadline"] - budget["started"], 7200)
        self.assertEqual(core.reads, [app.CORE_REPORTS_TEMPLATE] * 2)
        self.assertGreaterEqual(core.confirmation_reads, 1)

    def test_refuses_missing_stale_future_or_incompatible_live_reports(self):
        cases = (
            ("contactor", None, "contactor_horodatage_indisponible"),
            ("power", {"last_reported": "2026-12-03T13:59:59"}, "power_horodatage_indisponible"),
            ("power", {"last_reported": "2026-12-03T12:56:59Z"}, "power_horodatage_hors_limite"),
            ("contactor", {"last_reported": "2026-12-03T13:00:01Z"}, "contactor_horodatage_hors_limite"),
            ("power", {"state": "unavailable"}, "power_état_incompatible"),
            ("power", {"state": "nan"}, "power_état_incompatible"),
            ("contactor", {"state": "on"}, "contactor_état_incompatible"),
            ("power", {"last_updated": "2026-12-03T12:58:00Z"}, "power_instantané_incohérent"),
        )
        for name, change, reason in cases:
            with self.subTest(reason=reason, change=change):
                core = SimulatedCore()
                core.cached_stamp = core.stamp(-1)  # Do not fall back even to recent REST reports.
                if change is None:
                    del core.live[name]
                else:
                    core.live[name].update(change)
                commands, logs, budget = self.run_loop(core)
                self.assertEqual(commands, [])
                self.assertIn(reason, logs)
                self.assertIn("core.last_reported", logs)
                self.assertIsNone(budget["started"])

    def test_check_uses_time_after_acquisition(self):
        core = SimulatedCore()
        core.live["power"]["last_reported"] = core.stamp(-179)
        core.template_delay = 2
        commands, logs, _ = self.run_loop(core)
        self.assertEqual(commands, [])
        self.assertIn('"power_age_s": 181.0', logs)

    def test_refuses_when_the_template_endpoint_is_unavailable(self):
        core = SimulatedCore()
        core.template_error = TimeoutError("synthetic detail")
        commands, logs, _ = self.run_loop(core)
        self.assertEqual(commands, [])
        self.assertIn("preuve_core_indisponible", logs)
        self.assertNotIn("synthetic detail", logs)

    def test_fault_tempo_budget_and_pause_block_before_arming(self):
        for reason in ("défaut_chauffe", "rouge HP", "durée maximale atteinte", "pause_redémarrage"):
            with self.subTest(reason=reason):
                core = SimulatedCore()
                budget = None
                pause = 0
                if reason != "pause_redémarrage":
                    core.states.update({app.DAY: "55", app.NIGHT: "55"})
                if reason == "défaut_chauffe":
                    core.states[app.FAULT] = "on"
                elif reason == "rouge HP":
                    core.states[app.COLOR] = "rouge"
                elif reason == "durée maximale atteinte":
                    budget = {"started": core.now - 7200, "deadline": core.now}
                else:
                    pause = 60
                commands, logs, _ = self.run_loop(core, pause=pause, budget=budget)
                self.assertEqual(commands, [])
                self.assertEqual(core.reads, [])
                self.assertIn(reason, logs)

    def test_rereads_core_and_guards_after_arming_without_retrying(self):
        for reason in ("power_horodatage_hors_limite", "relecture_défaut_chauffe", "relecture_minuterie"):
            with self.subTest(reason=reason):
                core = SimulatedCore()

                def after_timer():
                    if reason == "power_horodatage_hors_limite":
                        core.live["power"]["last_reported"] = core.stamp(-181)
                    elif reason == "relecture_défaut_chauffe":
                        core.states.update({app.FAULT: "on", app.DAY: "55", app.NIGHT: "55"})
                    else:
                        core.states[app.TIMER] = "idle"

                core.after_timer = after_timer
                commands, logs, budget = self.run_loop(core, loops=3)
                expected = [("/services/timer/start", {"entity_id": app.TIMER, "duration": 7140})]
                if reason != "relecture_minuterie":
                    expected.append(("/services/timer/cancel", {"entity_id": app.TIMER}))
                self.assertEqual(commands, expected)
                self.assertIn(reason, logs)
                self.assertNotIn("Complément électrique autorisé", logs)
                self.assertEqual(budget["deadline"] - budget["started"], 7200)

    def test_unconfirmed_switch_on_does_not_repeat_the_request(self):
        core = SimulatedCore()
        core.acknowledge_on = False
        commands, logs, _ = self.run_loop(core, loops=3)
        paths = [path for path, _ in commands]
        self.assertEqual(paths.count("/services/timer/start"), 1)
        self.assertEqual(paths.count("/services/switch/turn_on"), 1)
        self.assertIn("contacteur non confirmé", logs)
        self.assertNotIn("Complément électrique autorisé", logs)
