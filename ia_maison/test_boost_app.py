"""Start the add-on against synthetic HA snapshots and temporary Supervisor data."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import app
import house_control as h
from test_boost_fixtures import (
    CIRCUIT_MODE, ROOM_A, ROOM_B, T, advance, put, put_flow_proof, snapshot, use_synthetic_entities,
)
from test_supervised_transport import Fake as SupervisorHTTP


class BoostStartupTest(unittest.TestCase):
    def test_native_reference_depends_on_legacy_pilot_and_configured_room(self):
        use_synthetic_entities(self)
        ac = "climate.lab_heat_pump"
        demand_at = T + 7 * 3600
        for legacy in (False, True):
            with self.subTest(legacy=legacy), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                options = root / "options.json"
                options.write_text(json.dumps({"inhibited_boost_rooms": [ROOM_A],
                                               "supervised_pilot_enabled": legacy}))
                (root / "thermal_profiles.json").write_text(json.dumps(
                    {"schema": 1, "rooms": {ROOM_B: {"air_conditioners": [ac]}}}))
                now = demand_at - 7 * 60
                rows = snapshot(now)
                rows[CIRCUIT_MODE]["state"] = "PERM JOUR"
                rows[h.PROOF]["attributes"]["zone_c_native_regime"] = "day"
                rows[ROOM_A]["attributes"]["current_temperature"] = 20.3
                put(rows, ac, "heat", now, hvac_action="heating")
                put(rows, "sun.sun", "below_horizon", now, elevation=-20, azimuth=270)

                supervisor = SupervisorHTTP()  # GET of the old add-on returns stopped/manual.

                def states():
                    advance(rows, now)
                    put_flow_proof(rows, now, int(now))
                    if now == demand_at:
                        rows[ROOM_A]["attributes"]["hvac_action"] = "heating"
                    return list(rows.values())

                def next_minute(event, timeout):
                    nonlocal now
                    now += 60
                    if now > demand_at:
                        event.set()

                with (
                    patch.multiple(app, DATA=root, STATUS={}, CATALOG={}, KNOWLEDGE=None, PROFILES=None,
                                   SUPERVISED_WEB=app.SupervisedWeb(), DECISION_PREVIEW=app.Preview()),
                    patch.object(app, "Path", side_effect=lambda path:
                                 options if path == "/data/options.json" else Path(path)),
                    patch.object(app.logging, "basicConfig"),
                    patch.object(app, "archive", return_value=0),
                    patch.dict(app.os.environ, {"SUPERVISOR_TOKEN": "synthetic"}),
                    patch.object(app, "read_states", states),
                    patch("supervised_transport._safe_opener", return_value=supervisor.open),
                    patch.object(h, "_safe_opener", return_value=supervisor.open),
                    patch.object(app, "ThreadingHTTPServer"),
                    patch("socket.socket.connect") as network,
                    patch.object(app.threading.Thread, "start"),
                    patch.object(app.threading.Event, "wait", next_minute),
                    patch.object(app.signal, "signal"),
                    patch.object(app.time, "time", lambda: now),
                ):
                    app.main()
                    network.assert_not_called()
                    self.assertTrue(all(call[0] == "GET" for call in supervisor.calls))
                    if not legacy:
                        self.assertTrue(supervisor.calls)
                    self.assertEqual(app.STATUS.get("supervised_pilot_enabled", False), legacy)
                    decision = app.STATUS["house_control"]["decision"]
                    self.assertEqual(decision["boost_policies"][ROOM_A]["action"], "inhibit")
                    self.assertEqual(decision["room_gains"][ROOM_B], (True, "climatisation_active"))
                saved = json.loads((root / "house_control.json").read_text())
                controls = saved.get("boost_observations", {})
                if legacy:
                    self.assertNotIn(ROOM_A, controls)
                else:
                    self.assertIn(ROOM_A, controls)
                    self.assertEqual(controls[ROOM_A]["kind"], "native")
                    self.assertEqual(controls[ROOM_A]["context"]["trigger"], "reprise_demande")
