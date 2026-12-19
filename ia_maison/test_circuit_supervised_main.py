"""Offline supervised Circuit C trials through the real add-on and verified MQTT wire."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import app
import heating_dashboard_http
import house_control as h
import test_boost_fixtures as lab
import test_circuit_ambient_main as ambient


class SupervisedCircuitMainTest(unittest.TestCase):
    def setUp(self):
        self.sim = ambient.CircuitAmbientMainTest()
        self.addCleanup(self.sim.doCleanups)
        self.sim.setUp()
        self.sim.proof["zone_c_bridge"].update(trial_guard_version=2, trial_guard={"state": "idle"})
        self.command_times = []
        self.statuses = []
        self.scenario = "warm"
        (self.sim.root / "thermal_profiles.json").write_text(json.dumps(
            {"schema": 1, "rooms": {room: {} for room in h.DANFOSS}}))

    def acquisition(self):
        sim = self.sim
        raw = sim.read_states()
        if self.scenario == "missing_flow_proof":
            sim.rows[h.FLOW_PROOF]["state"] = "unavailable"
        if self.scenario == "tank_load":
            sim.proof["hot_water_pump"] = "on"
            sim.rows[sim.channels["hot_water_pump"]]["state"] = "on"
        return raw

    def publish(self, request, timeout):
        self.command_times.append(self.sim.now)
        return self.sim.publish(request, timeout)

    def next_poll(self, event, delay):
        sim = self.sim
        status = app.STATUS["house_control"]["session"].get("supervised_circuit_trial", {})
        self.statuses.append((sim.now, dict(status)))
        if self.scenario == "manual_before_first_application" and sim.pending and sim.pending["target"] == 225:
            sim.change_at_bridge()
        accepted = len(sim.applied)
        sim.next_poll(event, delay)
        if len(sim.applied) > accepted:
            command = sim.applied[-1]
            bridge = sim.proof["zone_c_bridge"]
            if command.get("operation") == "trial":
                bridge["trial_guard"] = {"state": "active", "id": command["id"], "gate": command["gate"],
                                         "return_by": command["return_by"], "value": command["target"]}
            elif bridge.get("trial_guard", {}).get("id") == command["owner"]:
                sim.proof["zone_c_owners"].pop("day", None)
                bridge["trial_guard"].update(state="restored", return_id=command["id"], value=command["target"],
                                             source="controller_return")

    def run_addon(self, *, mode="armed", scenario="warm", minutes=65, adaptive=True, use_probe=True,
                  house=True, other_pilots=False, retry=""):
        """Restart as the add-on does, retaining its data, the native registers and the clock."""
        sim = self.sim
        sim.scenario, self.scenario, sim.last_minute = scenario, scenario, minutes
        options = {"house_control_enabled": house, "circuit_c_adaptive_enabled": adaptive,
                   "circuit_c_schedule": ambient.SCHEDULE}
        if other_pilots:
            options.update(active_circuit_c_enabled=True, supervised_pilot_enabled=True)
        if use_probe:
            options["circuit_c_ambient_sources"] = [use_probe if isinstance(use_probe, str) else "salon_tv_eve"]
        if mode is not None:
            options["circuit_c_supervised_trial"] = mode
        if retry:
            options["circuit_c_retry_expired_unstarted"] = retry
        path = sim.root / "options.json"
        path.write_text(json.dumps(options))
        with (
            patch.multiple(app, DATA=sim.root, STATUS={}, CATALOG={}, KNOWLEDGE=None, PROFILES=None,
                           SUPERVISED_WEB=app.SupervisedWeb(), DECISION_PREVIEW=app.Preview()),
            patch.object(app, "Path", side_effect=lambda name: path if name == "/data/options.json" else Path(name)),
            patch.dict(app.os.environ, {"SUPERVISOR_TOKEN": "lab-token"}),
            patch.object(app, "read_states", self.acquisition),
            patch.object(app, "_safe_opener", return_value=sim.render_report),
            patch.object(h, "_safe_opener", return_value=self.publish),
            patch.object(h.Backend, "clear", return_value=True),
            patch.object(app, "ThreadingHTTPServer"), patch.object(app.threading.Thread, "start"),
            patch.object(app.threading.Event, "wait", lambda event, delay: self.next_poll(event, delay)),
            patch.object(app.signal, "signal"), patch.object(app.time, "time", lambda: sim.now),
            patch.object(app.logging, "basicConfig"), patch.object(app, "archive", return_value=0),
            patch("socket.getaddrinfo", side_effect=AssertionError("network disabled")) as dns,
            patch("socket.socket.connect", side_effect=AssertionError("network disabled")) as network,
        ):
            app.main()
            dns.assert_not_called()
            network.assert_not_called()
            if other_pilots:
                self.assertFalse(app.STATUS["active_circuit_c"]["enabled"])
                self.assertIsNone(app.SUPERVISED_WEB.runner)
        self.assertEqual(json.loads(path.read_text()), options)

    def journal(self):
        return json.loads((self.sim.root / "house_control.json").read_text())

    def dashboard(self, at):
        status, raw, mime = heating_dashboard_http.get_journal(
            f"/api/v3/heating-journal?mode=local&at={at}", self.sim.root, at)
        self.assertEqual((status, mime), (200, heating_dashboard_http.JSON))
        return json.loads(raw)

    def test_one_owned_reduction_then_confirmed_return_before_deadline_without_retention(self):
        self.run_addon(minutes=148)
        sim = self.sim
        self.assertEqual([(c["before"], c["target"]) for c in sim.actions], [(230, 225), (225, 230)])
        self.assertEqual(sim.actions, sim.applied)
        first, restore = sim.actions
        self.assertIsNone(first["owner"])
        self.assertEqual(first["operation"], "trial")
        self.assertEqual(restore["owner"], first["id"])
        self.assertNotEqual(restore.get("operation"), "trial")
        self.assertTrue(sim.journals[0]["order"]["supervised_trial"])
        started = sim.journals[0]["supervised_circuit_trial"]["started_at"]
        deadline = sim.journals[0]["supervised_circuit_trial"]["deadline"]
        self.assertEqual(started, self.command_times[0])
        self.assertEqual(first["return_by"], deadline)
        self.assertGreater(started, lab.T)
        self.assertLess(self.command_times[0], deadline)
        self.assertEqual(deadline, started + 90 * 60)
        self.assertGreaterEqual(self.command_times[1], deadline - 2 * 60)
        self.assertLessEqual(self.command_times[1], deadline)
        self.assertGreater(self.command_times[1], self.command_times[0])
        self.assertIn("armed", {record.get("state") for t, record in self.statuses if t < self.command_times[0]})
        self.assertIn("active", {record.get("state") for _, record in self.statuses})
        self.assertFalse(sim.retained_seen)
        self.assertEqual(self.journal()["supervised_circuit_trial"]["state"], "restored")
        self.assertEqual(sim.proof["zone_c_day"], 23.)
        self.assertIsNone(sim.proof["zone_c_owners"].get("day"))
        self.assertEqual(sim.proof["zone_c_bridge"]["trial_guard"]["return_id"], restore["id"])
        active_view = self.dashboard(self.command_times[0] + 60)
        self.assertEqual(active_view["supervised_trial"]["state"], "active")
        self.assertFalse(any(event.get("confirmation", {}).get("kind") == "return"
                             for event in active_view["timeline"]))
        view = self.dashboard(sim.now)
        self.assertEqual(view["supervised_trial"]["state"], "restored")
        receipts = [e["confirmation"] for e in view["timeline"]
                    if e.get("confirmation", {}).get("status") == "confirmed"]
        self.assertEqual([(r["kind"], r["before_c"], r["target_c"]) for r in receipts],
                         [("step", 23., 22.5), ("return", 22.5, 23.)])
        # Leaving the same option armed across startup may not buy a second opportunity.
        self.run_addon(minutes=228)
        self.assertEqual(sim.actions, [first, restore])

    def use_icon(self, *, frozen=False, eve_extreme=False, drop_after_start=False):
        read = self.acquisition

        def read_icon():
            raw = read()
            sim = self.sim
            room = sim.rows[h.SALON]
            if frozen:
                room["last_reported"] = lab.iso(lab.T)
                room["last_updated"] = lab.iso(lab.T)
            else:
                # The ambient value need not change for a genuine HA report.
                room["last_reported"] = lab.iso(sim.now)
                room["last_updated"] = lab.iso(lab.T)
            room["attributes"]["current_temperature"] = 21.5
            if drop_after_start and sim.applied:
                room["state"] = "unavailable"
            if eve_extreme:
                sim.rows[h.SALON_PROBE]["state"] = "12.0"
            else:
                raw = [row for row in raw if row.get("entity_id") != h.SALON_PROBE]
            return raw

        self.acquisition = read_icon

    def test_icon_does_not_use_eve_for_supervised_reduction_or_return(self):
        self.use_icon(eve_extreme=True)
        self.run_addon(use_probe="salon_tv_icon", minutes=148)
        self.assertEqual([(c["before"], c["target"]) for c in self.sim.applied], [(230, 225), (225, 230)])
        self.assertEqual(self.sim.actions, self.sim.applied)
        order = self.sim.journals[0]["order"]
        self.assertEqual(order["context"]["comfort_sources"], {h.SALON: h.SALON})
        view = self.dashboard(self.command_times[0] + 60)
        icons = [r for r in view["rooms"] if r["temperature"].get("source") == "danfoss_icon"]
        self.assertEqual(len(icons), 1)
        self.assertEqual(icons[0]["temperature"]["value"], 21.5)
        self.assertEqual(self.journal()["supervised_circuit_trial"]["state"], "restored")

    def test_icon_replace_expired_authorization_and_revert_once(self):
        expired = {"state":"expired","armed_at":lab.T-86401,"arm_expires_at":lab.T-1}
        (self.sim.root / "house_control.json").write_text(json.dumps({
            "schema":1,"phase":"idle","events":[],"supervised_circuit_trial":expired}))
        self.use_icon(eve_extreme=True)
        self.run_addon(use_probe="salon_tv_icon", minutes=148, retry=str(expired["armed_at"]))
        self.assertEqual(self.journal()["retired_unstarted_circuit_trial"], expired)
        self.assertEqual(self.journal()["supervised_circuit_trial"]["state"], "restored")
        self.assertEqual([(c["before"], c["target"]) for c in self.sim.applied], [(230, 225), (225, 230)])
        self.run_addon(use_probe="salon_tv_icon", minutes=175, retry=str(expired["armed_at"]))
        self.assertEqual(len(self.sim.actions), 2)

    def test_icon_rejects_repeated_poll_of_frozen_report_even_with_eve(self):
        self.use_icon(frozen=True, eve_extreme=True)
        self.run_addon(use_probe="salon_tv_icon", minutes=65)
        self.assertEqual(self.sim.actions, [])

    def test_icon_loss_after_start_returns_without_falling_back_to_eve(self):
        self.use_icon(drop_after_start=True)
        self.run_addon(use_probe="salon_tv_icon", minutes=148)
        self.assertEqual([(c["before"], c["target"]) for c in self.sim.applied], [(230, 225), (225, 230)])
        self.assertEqual(self.journal()["supervised_circuit_trial"]["state"], "restored")
        self.assertLess(self.command_times[-1] - self.command_times[0], 90 * 60)

    def test_no_opt_in_leaves_default_automation_off(self):
        self.run_addon(mode=None, adaptive=False)
        self.assertEqual(self.sim.actions, [])

    def test_disarmed_preserves_observation_without_a_command(self):
        self.run_addon(mode="disarmed")
        self.assertEqual(self.sim.actions, [])
        self.assertEqual(self.statuses[-1][1]["state"], "disarmed")

    def test_armed_without_ambient_opt_in_does_not_fall_back_to_head(self):
        self.run_addon(use_probe=False)
        self.assertEqual(self.sim.actions, [])

    def test_unused_authorization_can_be_cancelled_but_not_replayed(self):
        self.run_addon(scenario="cold", minutes=2)
        self.run_addon(mode="disarmed", minutes=4)
        self.assertEqual(self.journal()["supervised_circuit_trial"]["state"], "cancelled")
        self.run_addon(minutes=72)
        self.assertEqual(self.sim.actions, [])
        self.assertEqual(self.statuses[-1][1]["state"], "cancelled")

    def test_unused_authorization_expires_after_a_day_including_a_restart(self):
        self.run_addon(scenario="cold", minutes=2)
        saved = self.journal()["supervised_circuit_trial"]
        self.assertEqual(saved["armed_at"], lab.T)
        self.assertEqual(saved["arm_expires_at"], lab.T + 24*3600)
        self.sim.now = saved["arm_expires_at"] + 1
        self.run_addon(minutes=5)
        self.assertEqual(self.sim.actions, [])
        self.assertEqual(self.statuses[-1][1]["state"], "expired")

    def test_disagreement_at_last_read_blocks_the_authorized_step(self):
        self.run_addon(scenario="conflicting_reread")
        self.assertTrue(self.sim.changed_on_reread)
        self.assertEqual(self.sim.actions, [])

    def test_old_bridge_without_autonomous_return_capability_receives_nothing(self):
        del self.sim.proof["zone_c_bridge"]["trial_guard_version"]
        self.run_addon()
        self.assertEqual(self.sim.actions, [])

    def test_cold_probe_vetoes_trial(self):
        self.run_addon(scenario="cold")
        self.assertEqual(self.sim.actions, [])

    def test_one_probe_observation_vetoes_trial(self):
        self.run_addon(scenario="single")
        self.assertEqual(self.sim.actions, [])

    def test_stale_probe_observation_vetoes_trial(self):
        self.run_addon(scenario="frozen")
        self.assertEqual(self.sim.actions, [])

    def test_missing_hydraulic_proof_vetoes_trial(self):
        self.run_addon(scenario="missing_flow_proof")
        self.assertEqual(self.sim.actions, [])

    def test_domestic_water_load_vetoes_trial(self):
        self.run_addon(scenario="tank_load")
        self.assertEqual(self.sim.actions, [])

    def test_unresolved_incident_vetoes_trial(self):
        room = lab.ROOM_A
        incident = {"reason": "absence_de_confirmation", "opened_at": lab.T-10,
                    "command": {"sent_at": lab.T-60, "order": {
                        "eid": room, "zone": room, "before": 20., "goal": 20., "want": 21.,
                        "end": lab.T + 15 * 60, "slot_end": lab.T + 4 * 3600}}}
        saved = {"schema": 1, "phase": "idle", "events": [], "cooldown": {}, "danfoss_incidents": {room: incident}}
        self.assertTrue(h.validated_record(saved))
        (self.sim.root / "house_control.json").write_text(json.dumps(saved))
        self.run_addon()
        self.assertEqual(self.sim.actions, [])
        self.assertNotIn("resolved_at", self.journal()["danfoss_incidents"][room])

    def test_manual_intervention_during_trial_takes_precedence(self):
        self.run_addon(scenario="manual", minutes=96)
        self.assertEqual([c["target"] for c in self.sim.actions], [225])
        self.assertEqual(self.sim.proof["zone_c_day"], 24.)
        self.assertEqual(self.sim.proof["zone_c_owners"], {})

    def test_manual_change_before_first_bridge_application_blocks_the_physical_step(self):
        self.run_addon(scenario="manual_before_first_application", minutes=96)
        self.assertEqual([c["target"] for c in self.sim.rejected], [225])
        self.assertEqual(self.sim.applied, [])
        self.assertEqual(self.sim.proof["zone_c_day"], 24.)
        self.assertEqual(self.sim.proof["zone_c_owners"], {})

    def test_manual_change_before_return_bridge_application_blocks_the_physical_return(self):
        self.run_addon(scenario="manual_at_bridge", minutes=96)
        self.assertEqual([c["target"] for c in self.sim.applied], [225])
        self.assertEqual([c["target"] for c in self.sim.rejected], [230])
        self.assertEqual(self.sim.rejected[0]["owner"], self.sim.applied[0]["id"])
        self.assertEqual(self.sim.proof["zone_c_day"], 24.)
        projected = self.dashboard(self.sim.now)
        self.assertFalse(any(e.get("confirmation", {}).get("kind") == "return" for e in projected["timeline"]))

    def test_disabling_house_with_both_historical_pilots_requested_allows_only_the_owned_return(self):
        self.run_addon(minutes=60)
        self.assertEqual([c["target"] for c in self.sim.applied], [225])
        self.run_addon(mode="disarmed", house=False, other_pilots=True, minutes=100)
        self.assertEqual([c["target"] for c in self.sim.applied], [225, 230])
        self.assertEqual(self.sim.applied[1]["owner"], self.sim.applied[0]["id"])
        self.assertEqual(self.journal()["supervised_circuit_trial"]["state"], "restored")
        self.assertFalse(self.sim.retained_seen)

    def test_disarming_at_restart_returns_owned_step_without_waiting_for_expiry(self):
        self.run_addon(minutes=60)
        self.assertEqual([c["target"] for c in self.sim.applied], [225])
        change_at = self.sim.now
        self.run_addon(mode="disarmed", minutes=96)
        first, restore = self.sim.applied
        self.assertEqual((restore["target"], restore["owner"]), (230, first["id"]))
        self.assertLessEqual(self.command_times[1] - change_at, 2*60)
        self.assertFalse(self.sim.retained_seen)
        self.assertEqual(self.sim.proof["zone_c_day"], 23.)


if __name__ == "__main__":
    unittest.main()
