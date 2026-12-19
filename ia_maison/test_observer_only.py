"""Replay minute-by-minute HA cache reads through the standalone observer."""
from copy import deepcopy
from io import BytesIO
import json
import unittest
from unittest.mock import patch

import app
import house_control as h
import observer_only as standalone
from shadow_autonomy import SimulatedBridge
import test_boost_fixtures as lab
import test_circuit_supervised_main as supervised


class ObservationOnlyTest(unittest.TestCase):
    def setUp(self):
        self.bridge = supervised.SupervisedCircuitMainTest()
        self.addCleanup(self.bridge.doCleanups)
        self.bridge.setUp()
        self.bridge.use_icon()
        self.sim = self.bridge.sim
        self.sim.scenario = "warm"
        self.options = dict(v2_observation_enabled=True,
                            circuit_c_schedule=supervised.ambient.SCHEDULE,
                            v2_secondary_rooms=[], inhibited_boost_rooms=[])
        # Preserve the lab's device aliases after indexing the simulated HA response.
        index_rows = standalone.index_rows
        self.enterContext(patch.object(standalone, "index_rows",
                                       lambda rows: lab.LabStates(index_rows(rows))))
        # Even a caught exception from a forbidden call must fail the test.
        for cls, methods in (
            (h.Backend, ("__init__", "write", "write_circuit")),
            (SimulatedBridge, ("write", "write_circuit")),
            (h.Coordinator, ("step", "_step", "observe_trial_permit")),
            (app.ActiveController, ("__init__",)),
            (app.PilotRunner, ("__init__",)),
            (app, ("main",)),
        ):
            for name in methods:
                forbidden = self.enterContext(patch.object(cls, name, side_effect=AssertionError(name)))
                self.addCleanup(forbidden.assert_not_called)
        for name in ("socket.getaddrinfo", "socket.socket.connect"):
            forbidden = self.enterContext(patch(name, side_effect=AssertionError("network disabled")))
            self.addCleanup(forbidden.assert_not_called)
        self.monitor = self.start_monitor()

    def start_monitor(self):
        monitor = standalone.Monitor(self.sim.root, self.options)
        self.addCleanup(monitor.close)
        return monitor

    def poll(self, minute, *, omit=None):
        self.sim.minute = minute
        self.sim.now = lab.T + minute * 60
        raw = self.bridge.acquisition()
        if omit:
            self.sim.rows[omit].pop("last_reported")
        before = deepcopy(raw)
        status = self.monitor.poll(raw, self.sim.now)
        self.assertEqual(raw, before)
        self.assertIs(status["control"], False)
        view = status["v2_observation"]
        self.assertIs(view["control"], False)
        self.assertEqual(view["at"], self.sim.now)
        self.assertNotIn(self.sim.proof["zone_c_bridge"]["gate"], json.dumps(status, allow_nan=False))
        return view

    def tearDown(self):
        self.assertFalse(self.sim.actions)
        self.assertFalse(self.bridge.command_times)
        for name in ("house_control.json", "supervised_pilot.json", "active_control.json",
                     "offline-autonomy.json"):
            self.assertFalse((self.sim.root / name).exists())

    def test_control_settings_cannot_be_imported_from_the_primary_application(self):
        for key, value in (("house_control_enabled", True), ("circuit_c_supervised_trial", "armed"),
                           ("supervised_pilot_enabled", True), ("active_circuit_c_enabled", True),
                           ("circuit_c_rearm", "lab"), ("v2_observation_enabled", "true")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                standalone.Monitor(self.sim.root, {**self.options, key: value})

    def test_acquisition_reads_only_states_and_missing_publication_times(self):
        calls = []
        raw = self.bridge.acquisition()
        room = self.sim.rows[lab.ROOM_A]
        reported = room.pop("last_reported")

        def read(request, timeout):
            route = (request.get_method(), request.full_url)
            calls.append(route)
            if route == ("GET", h.ROOT + "/states"):
                result = raw
            elif route == ("POST", h.ROOT + "/template"):
                self.assertIn(lab.ROOM_A, json.loads(request.data)["template"])
                result = [dict(entity_id=lab.ROOM_A, state=room["state"], context=h.ctx(room),
                               updated=room["last_updated"], reported=reported)]
            else:
                self.fail("Unexpected service call")
            response = BytesIO(json.dumps(result).encode())
            response.geturl = lambda: request.full_url
            response.getcode = lambda: 200
            return response

        with patch.object(standalone.time, "time", return_value=self.sim.now):
            received = standalone.acquire("lab-token", read)
        self.assertEqual(calls, [("GET", h.ROOT + "/states"), ("POST", h.ROOT + "/template")])
        self.assertEqual(standalone.index_rows(received)[lab.ROOM_A]["last_reported"], reported)
        view = self.monitor.poll(received, self.sim.now)
        self.assertNotIn("lab-token", json.dumps(view))

    def test_complete_real_cache_path_proposes_without_dispatch_or_replay(self):
        for minute in range(52):
            view = self.poll(minute)
            self.assertEqual(view["proposal"]["target"], 22.5 if minute == 51 else None)
        self.assertEqual(view["proposal"]["lever"], "circuit_c")
        self.assertEqual(view["observed_c"], 23.)
        self.assertEqual(view["evidence"]["observed_s"], 45 * 60)
        self.assertGreaterEqual(view["evidence"]["cycles"], 3)
        self.assertEqual(view["rooms"][h.SALON]["measured"], 21.5)
        self.assertEqual(view["rooms"][h.SALON]["target"], 21.5)
        self.monitor.close()
        self.monitor = self.start_monitor()
        self.assertIsNone(self.poll(52)["proposal"]["target"])

    def test_brief_missing_report_retains_evidence_and_requires_fresh_readings(self):
        for minute in range(67):
            view = self.poll(minute, omit=lab.ROOM_A if minute == 50 else None)
            if minute == 50:
                self.assertIn(lab.ROOM_A, view["missing"])
            if minute == 51:
                evidence = view["evidence"]
                self.assertEqual(evidence["observed_s"], 43 * 60)
                self.assertEqual(evidence["unknown_s"], 120)
                self.assertEqual(evidence["fresh_remaining_s"], 900)
            self.assertEqual(view["proposal"]["target"], 22.5 if minute == 66 else None)

    def test_other_owner_and_active_trial_guard_each_suspend_comparison(self):
        for minute in range(52):
            view = self.poll(minute)
        self.assertEqual(view["proposal"]["target"], 22.5)
        self.sim.proof["zone_c_owners"] = {"day": "other-owner"}
        owned = self.poll(52)
        self.assertEqual(owned["state"], "blocked")
        self.assertNotIn("proposal", owned)
        self.sim.proof["zone_c_owners"] = {}
        self.sim.proof["zone_c_bridge"]["trial_guard"] = {"state": "active", "id": "other-trial"}
        guarded = self.poll(53)
        self.assertEqual(guarded["state"], "blocked")
        self.assertNotIn("proposal", guarded)
        self.sim.proof["zone_c_bridge"]["trial_guard"] = {"state": "idle"}
        self.assertIsNone(self.poll(54)["proposal"]["target"])

    def test_hot_water_blocks_even_at_the_first_eligible_minute(self):
        for minute in range(51):
            self.poll(minute)
        self.bridge.scenario = "tank_load"
        view = self.poll(51)
        self.assertIsNone(view["proposal"]["target"])
        self.assertIn("sanitaire", view["message"])
