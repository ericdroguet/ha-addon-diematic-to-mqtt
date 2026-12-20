"""Operator selection, temporal dashboard scope, and interlocks at real add-on startup."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import app
import heating_dashboard_http as http
import heating_history
import heating_journal
import heating_trial_status as trial
import house_control as house
import test_circuit_ambient_main as bench
import test_circuit_supervised_main as supervision
import test_boost_fixtures as lab


class TrialStatusTest(unittest.TestCase):
    def startup_fixture(self):
        case = supervision.SupervisedCircuitMainTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        return case

    def test_unavailable_first_get_cannot_delay_or_renew_authorization(self):
        case = self.startup_fixture()
        sim = case.sim
        started = sim.now
        observed = []

        def offline():
            path = sim.root/"house_control.json"
            data = json.loads(path.read_text()) if path.exists() else {}
            observed.append(data.get("supervised_circuit_trial", {}).copy())
            raise OSError("synthetic HA outage")

        def advance(event, delay):
            if len(observed) == 1:
                sim.now = started + 86401
            else:
                event.set()

        with patch.object(case, "acquisition", offline), patch.object(case, "next_poll", advance):
            case.run_addon(mode="armed", other_pilots=True)
        self.assertEqual(len(observed), 2)
        self.assertEqual(observed[0], {"state":"armed", "armed_at":started, "arm_expires_at":started+86400})
        permit = case.journal()["supervised_circuit_trial"]
        self.assertEqual((permit["state"], permit["armed_at"], permit["arm_expires_at"]),
                         ("expired", started, started+86400))
        case.run_addon(mode="armed", minutes=65, other_pilots=True)
        self.assertEqual(case.journal()["supervised_circuit_trial"], permit)
        self.assertEqual(sim.actions, [])

    def test_unreadable_ledger_survives_armed_start_and_normal_acquisition(self):
        case = self.startup_fixture()
        path = case.sim.root/"house_control.json"
        path.write_bytes(b"{invalid")
        case.run_addon(mode="armed", minutes=65, other_pilots=True)
        self.assertEqual(path.read_bytes(), b"{invalid")
        self.assertEqual(case.sim.actions, [])

    def test_failed_arm_write_stops_startup_before_first_read_or_command(self):
        case = self.startup_fixture()
        with patch.object(house.Coordinator, "store", side_effect=OSError("synthetic write failure")), \
                patch.object(case, "acquisition") as read:
            with self.assertRaises(OSError):
                case.run_addon(mode="armed", other_pilots=True)
        read.assert_not_called()
        self.assertEqual(case.sim.actions, [])

    def test_omitting_option_preserves_existing_authority_and_explicit_unknown_is_disarmed(self):
        for raw, expected in (("disabled", None), ("disarmed", "disarmed"), ("armed", "armed"),
                              ("on", "disarmed"), (False, "disarmed"), (None, "disarmed"), ([], "disarmed")):
            with self.subTest(raw=raw):
                self.assertEqual(trial.selection(raw), expected)
        manifest = Path(__file__).with_name("config.yaml").read_text()
        # Dedicated pilot defaults to both permissions off.
        self.assertNotIn("circuit_c_supervised_trial:", manifest)
        self.assertNotIn("house_control_enabled:", manifest)
        self.assertIn("enabled: false", manifest)
        self.assertIn("trial: false", manifest)
        self.assertEqual(app.APP_VERSION, "0.2.4.15-pilot.1")

    def test_heartbeat_requires_real_guard_capability_and_never_returns_gate(self):
        now = 2000
        rows = {house.PROOF: {"state": str(now), "attributes": {"read_at": now,
                "zone_c_bridge": {"state": "ready", "gate": "a"*32, "trial_guard_version": True},
                "zone_c_command_topic": "synthetic/zoneC/verified/set"}}}
        session = {"supervised_circuit_trial": {"enabled_mode": "armed", "state": "armed"}}
        first = trial.capture(session, rows, now, house)
        self.assertFalse(first["guard_capable"])
        rows[house.PROOF]["attributes"]["zone_c_bridge"]["trial_guard_version"] = 2
        self.assertTrue(trial.capture(session, rows, now, house)["guard_capable"])
        self.assertEqual(trial.capture(session, rows, now+200, house)["bridge"], "unavailable")
        self.assertEqual(trial.capture(session, rows, now-1, house)["bridge"], "unavailable")
        self.assertNotIn("synthetic", json.dumps(first))
        self.assertNotIn("a"*32, json.dumps(first))

    def test_projected_bridge_and_trial_transitions_are_preserved_at_each_instant(self):
        def observation(t, state, bridge):
            return {"at":t, "supervised_trial":{"state":state, "enabled_mode":"armed", "armed_at":9,
                    "arm_expires_at":120, "started_at":10, "deadline":100, "bridge":bridge,
                    "return_reason":"essai_unique_echeance", "id":"SECRET", "topic":"SECRET",
                    "returned_at":15, "guard_state":"active"}}
        events = [observation(10,"pending","available"), observation(13,"active","unavailable"),
                  observation(15,"restored","available")]
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            database = directory / "heating_journal_v3.sqlite3"
            for e in events:
                heating_history.record(database, e)
            for t, state, bridge, changed in ((10,"pending","available",None), (13,"active","unavailable",13),
                                             (15,"restored","available",15)):
                status, body, _ = http.get_journal(f"/api/v3/heating-journal?at={t}", directory, 20)
                self.assertEqual(status, 200)
                value = json.loads(body)["supervised_trial"]
                self.assertEqual((value["state"],value["bridge"]), (state,bridge))
                self.assertEqual(heating_journal.timestamp(value["bridge_changed_at"]), changed)
                self.assertEqual(heating_journal.timestamp(value["deadline"]), 100)
                self.assertEqual(heating_journal.timestamp(value["arm_expires_at"]), 120)
                self.assertEqual(heating_journal.timestamp(value["returned_at"]), 15 if t==15 else None)
                self.assertNotIn(b"SECRET", body)
            before = database.read_bytes()
            status, html, _ = http.get_journal("/chauffage", directory, 20)
            self.assertEqual(status, 200)
            self.assertIn("Restitution confirmée", html.decode())
            self.assertIn("Échéance de restitution", html.decode())
            self.assertNotIn(b"<form", html)
            self.assertNotIn(b"<button", html)
            status, _, _ = http.get_journal("/api/v3/heating-journal?arm=true", directory, 20)
            self.assertEqual(status, 400)
            self.assertEqual(before, database.read_bytes())

    def test_historical_bridge_receipt_preserves_the_current_setting_and_does_not_invent_an_ack(self):
        event = {"at": 90, "supervised_trial": {"state":"restored_history", "enabled_mode":"disarmed",
                 "started_at":10, "deadline":60, "returned_at":58, "guard_state":"restored_history",
                 "guard_source":"bridge_deadline", "return_reason":"essai_unique_restitution_historique_confirmee"},
                 "decision":{"action":"observe", "reason":"essai_unique_restitution_historique_confirmee",
                             "observed_setting":{"value":24, "unit":"°C","origin":"measured","at":89}}}
        view = heating_journal.project({"schema_version":1,"events":[event]}, mode="local", as_of=90)
        self.assertEqual(view["decision"]["observed_setting"]["value"], 24)
        self.assertEqual(heating_journal.timestamp(view["supervised_trial"]["returned_at"]), 58)
        self.assertEqual(view["timeline"][0]["action"], "observe")
        self.assertNotIn("confirmation", view["timeline"][0])

    def run_with_options(self, options, record=None):
        sim = bench.CircuitAmbientMainTest()
        self.addCleanup(sim.doCleanups)
        sim.setUp()
        if record is not None:
            (sim.root/"house_control.json").write_text(json.dumps(record))
        path = sim.root/"options.json"
        write = Path.write_text

        def replace_options(target, body, *args, **kwargs):
            if target == path:
                body = json.dumps(options)
            return write(target, body, *args, **kwargs)

        with patch.object(Path, "write_text", replace_options):
            view = sim.replay("warm", configured=False, minutes=2)
        status, body, _ = http.get_journal("/api/v3/heating-journal", sim.root, sim.now)
        self.assertEqual(status, 200)
        self.assertFalse(sim.actions)
        return view, json.loads(body), sim

    def test_selecting_arm_alone_does_not_enable_other_controllers_or_ambient_sensor(self):
        options = {"circuit_c_supervised_trial":"armed", "supervised_pilot_enabled":True, "active_circuit_c_enabled":True}
        with patch.object(app, "PilotRunner", side_effect=AssertionError("competing pilot started")):
            view, snapshot, _ = self.run_with_options(options)
        self.assertFalse(view["enabled"])
        self.assertFalse(view["decision"].get("order"))
        self.assertEqual(snapshot["supervised_trial"]["enabled_mode"], "armed")

    def test_consumed_trial_blocks_old_pilots_even_after_the_operator_removes_the_option(self):
        record = {"schema":1,"phase":"idle","supervised_circuit_trial":{"state":"restored", "returned_at":lab.T-300}}
        options = {"supervised_pilot_enabled":True, "active_circuit_c_enabled":True}
        with patch.object(app, "PilotRunner", side_effect=AssertionError("competing pilot started")):
            _, snap, _ = self.run_with_options(options, record)
        self.assertEqual((snap["supervised_trial"]["enabled_mode"], snap["supervised_trial"]["state"]), ("disabled","restored"))
