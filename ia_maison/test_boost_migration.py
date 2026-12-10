"""Exercise add-on migration in an invented one-actuator installation."""
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import app
import house_control as h


ROOM = "climate.lab_emitter"
PROGRAM = "select.lab_program"
MODE = "select.lab_mode"
STATE = "select.lab_state"
PROOF = "sensor.lab_sample"
START = datetime(2041, 4, 9, 10, 5, tzinfo=timezone.utc)
BASE, BOOST, AMBIENT = 20.0, 20.5, 18.7
ORIGINAL, APPLIED, RETURNED = "lab-program", "lab-raised", "lab-restored"


def legacy_session():
    """Construct the old schema from the lab scenario, independently of the reader."""
    sent = START.timestamp() + 60
    confirmed = sent + 60
    action = {"zone": ROOM, "before": BASE, "want": BOOST, "start_temp": AMBIENT}
    order = {**action, "eid": ROOM, "goal": BASE, "end": sent + 1200,
             "slot_end": START.replace(hour=17, minute=35).timestamp(),
             "refs": {ROOM: ORIGINAL},
             "comfort_context": {"source": "thermostat", "house": "at_home", "regime": "day"},
             "baseline": {ROOM: {"temperature": AMBIENT, "goal": BASE, "trend": None}}}
    events = [{**action, "at": at, "event": name, "end_temp": None}
              for at, name in ((sent, "intention_commande"), (confirmed, "commande_confirmee_dans_ha"))]
    return {"schema": 1, "phase": "active", "order": order, "sent_at": sent, "events": events,
            "reason": events[-1]["event"], "cooldown": {}, "receipt": {ROOM: APPLIED},
            "owned": {ROOM: APPLIED}, "confirmed_update": sent, "danfoss_dispatch": "contexte_recu"}


class Lab:
    def __init__(self):
        self.now = START.timestamp()
        self.target, self.context, self.updated = BASE, ORIGINAL, self.now
        self.pending = None
        self.calls = []

    def states(self):
        def row(entity, state, attrs=None, context="lab-setting", updated=None):
            return {"entity_id": entity, "state": str(state), "attributes": attrs or {},
                    "context": {"id": context},
                    "last_reported": datetime.fromtimestamp(self.now, timezone.utc).isoformat(),
                    "last_updated": datetime.fromtimestamp(updated or START.timestamp(), timezone.utc).isoformat()}

        return [row(ROOM, "auto", {"temperature": self.target, "current_temperature": AMBIENT,
                                  "at_home_setpoint": BASE, "away_setpoint": 16., "room_state": "Normal",
                                  "hvac_action": "heating", "schedule": {d: ["08:25-17:35"] for d in h.DAYS}},
                    self.context, self.updated),
                row(PROGRAM, "schedule"), row(MODE, "schedule"), row(STATE, "at_home"),
                row(PROOF, self.now, {"read_at": self.now, "hot_water_pump": "off", "zone_c_pump": "on",
                                      "zone_c_native_regime": "day", "zone_c_departure_temp": 48., "ext_temp": 6.})]

    @contextmanager
    def websocket(self, *args, **kwargs):
        messages = deque([{"type": "auth_required"}])

        def send(raw):
            message = json.loads(raw)
            if message["type"] == "auth":
                messages.append({"type": "auth_ok"})
                return
            target = message["service_data"]["temperature"]
            self.calls.append((message["domain"], message["service"], message["target"], target))
            receipt = RETURNED if target == BASE else APPLIED
            self.pending = (target, receipt, self.now)
            messages.append({"id": message["id"], "type": "result", "success": True,
                             "result": {"context": {"id": receipt}}})

        yield SimpleNamespace(send=send, recv=lambda **_: json.dumps(messages.popleft()))


class BoostMigrationTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.lab = Lab()

    def boot(self, start, polls):
        lab = self.lab
        options = self.root / "options.json"
        original = options.read_bytes()
        lab.now = start
        phases = []

        def next_poll(event, timeout):
            phases.append(app.STATUS["house_control"]["session"]["phase"])
            if lab.pending:
                lab.target, lab.context, lab.updated = lab.pending
                lab.pending = None
            lab.now += 60
            if len(phases) == polls:
                event.set()

        with (
            patch.multiple(h, DANFOSS={ROOM: PROGRAM}, KEYS={ROOM}, PROOF=PROOF,
                           HOUSE_MODE=MODE, HOUSE_STATE=STATE, PARIS=timezone.utc),
            patch.multiple(app, DATA=self.root, STATUS={}, CATALOG={}, KNOWLEDGE=None, PROFILES=None,
                           SUPERVISED_WEB=app.SupervisedWeb(), DECISION_PREVIEW=app.Preview()),
            patch.object(app, "Path", side_effect=lambda path:
                         options if path == "/data/options.json" else Path(path)),
            patch.dict(app.os.environ, {"SUPERVISOR_TOKEN": "lab-token"}),
            patch.object(app, "read_states", lab.states),
            patch.object(h.Backend, "clear", return_value=True),
            patch.object(h.Backend, "read_confirmation", side_effect=lambda _: {ROOM: lab.states()[0]}),
            patch.object(h, "connect", lab.websocket),
            patch.object(app, "ThreadingHTTPServer"),
            patch.object(app.threading.Thread, "start"),
            patch.object(app.threading.Event, "wait", next_poll),
            patch.object(app.signal, "signal"),
            patch.object(app.time, "time", lambda: lab.now),
            patch.object(app.logging, "basicConfig"),
            patch.object(app, "archive", return_value=0),
            patch("socket.socket.connect", side_effect=AssertionError("unexpected connection")) as network,
        ):
            app.main()
            network.assert_not_called()
            self.assertEqual(options.read_bytes(), original)
            self.assertIsNone(app.STATUS["house_control"]["error"])
            self.assertFalse(app.STATUS["active_circuit_c"]["enabled"])
            self.assertIsNone(app.SUPERVISED_WEB.runner)
            return app.STATUS, phases

    def test_owned_overdue_override_from_02410_is_restored_once(self):
        journal = self.root / "house_control.json"
        old = legacy_session()
        journal.write_text(json.dumps(old))
        (self.root / "options.json").write_text('{"poll_seconds":60, "house_control_enabled":true}\n')
        self.lab.target, self.lab.context, self.lab.updated = BOOST, APPLIED, old["sent_at"]
        start = old["order"]["end"] + 5
        status, phases = self.boot(start, 3)
        self.assertTrue(status["house_control"]["enabled"])
        self.assertEqual(phases, ["returning", "idle", "idle"])
        saved = json.loads(journal.read_text())
        self.assertEqual(saved["events"][:2], old["events"])
        self.assertEqual(saved["reason"], "retour_confirme_dans_ha")
        self.assertIsNone(saved["order"])
        self.assertEqual((self.lab.target, self.lab.context), (BASE, RETURNED))
        _, restarted = self.boot(start + 180, 2)
        self.assertEqual(restarted, ["idle", "idle"])
        self.assertEqual(self.lab.calls, [("climate", "set_temperature", {"entity_id": ROOM}, BASE)])

    def test_default_options_leave_all_pilots_disarmed_with_a_cold_room(self):
        (self.root / "options.json").write_text('{"poll_seconds":60}\n')
        status, phases = self.boot(START.timestamp(), 4)
        self.assertFalse(status["house_control"]["enabled"])
        self.assertFalse(status["autonomous_control"])
        self.assertFalse(status["control"])
        self.assertEqual(phases, ["idle"] * 4)
        decision = status["house_control"]["decision"]
        self.assertEqual(decision["proposed"]["zone"], ROOM)
        self.assertEqual(decision["boost_policies"][ROOM]["action"], "normal")
        self.assertEqual(self.lab.calls, [])
