import tempfile
import unittest
from pathlib import Path

import house_control as h
from test_boost_fixtures import (
    ROOM_A, ROOM_B, Fake, T, add_paired_room, advance, cold, snapshot, use_synthetic_entities,
)


class InhibitBoostTest(unittest.TestCase):
    def setUp(self):
        use_synthetic_entities(self)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "journal.json"
        self.backend = Fake()
        self.rows = snapshot()

    def coordinator(self, rooms):
        return h.Coordinator(self.path, self.backend, enabled=True, inhibited_boost_rooms=rooms)

    def tick(self, controller, seconds):
        advance(self.rows, T + seconds)
        status = controller.step(self.rows, {}, T + seconds)
        self.assertIsNone(status["error"])
        return status

    def test_inhibition_is_scoped_and_reversible(self):
        cold(self.rows, ROOM_A, 19.8)
        cold(self.rows, ROOM_B, 20.4)
        control = self.coordinator([ROOM_A])
        self.assertEqual(self.tick(control, 0)["decision"]["room_decisions"][ROOM_A],
                         "boost_inhibe_par_configuration")
        self.tick(control, 60)
        self.assertEqual(self.backend.actions, [(ROOM_B, 22., 21.5)])
        self.assertEqual(self.coordinator([]).plan(self.rows, {}, T + 60)["order"]["zone"], ROOM_A)

    def test_enabling_inhibition_during_an_owned_eve_boost_allows_return(self):
        add_paired_room(self.rows)
        original = self.coordinator([])
        self.tick(original, 0)
        self.tick(original, 60)
        self.backend.apply(self.rows, T + 60)
        self.assertEqual(self.tick(original, 120)["session"]["phase"], "active")
        resumed = self.coordinator([h.EVE])
        for seconds in range(180, 1261, 60):
            phase = self.tick(resumed, seconds)["session"]["phase"]
            if phase == "returning":
                self.backend.apply(self.rows, T + seconds)
                self.assertEqual(self.tick(resumed, seconds + 60)["session"]["phase"], "idle")
                break
        self.assertEqual(self.backend.actions, [(h.LEAD, 22., 21.5), (h.LEAD, 21.5, 21.5)])

    def test_invalid_option_and_empty_list(self):
        cold(self.rows, ROOM_A)
        for invalid in (ROOM_A, ["climate.fixture_unknown"]):
            with self.subTest(invalid=invalid), self.assertLogs("house_control", level="ERROR"):
                self.assertIsNone(self.coordinator(invalid).plan(self.rows, {}, T)["order"])
        self.assertEqual(self.coordinator([]).plan(self.rows, {}, T)["order"]["zone"], ROOM_A)

    def test_corrupt_learning_metadata_cannot_prevent_an_owned_return(self):
        cold(self.rows, ROOM_A)
        control = self.coordinator([])
        self.tick(control, 0)
        self.tick(control, 60)
        self.backend.apply(self.rows, T + 60)
        self.assertEqual(self.tick(control, 120)["session"]["phase"], "active")
        control.store(boost_observations=None, boost_episodes=[{}], boost_policy_changes=[{}])
        resumed = self.coordinator([])
        cold(self.rows, ROOM_B)
        self.rows[ROOM_A]["attributes"]["current_temperature"] = 21.5
        for elapsed in range(180, 1261, 60):
            phase = self.tick(resumed, elapsed)["session"]["phase"]
            if phase == "returning":
                self.backend.apply(self.rows, T + elapsed)
                self.assertEqual(self.tick(resumed, elapsed + 60)["session"]["phase"], "idle")
                break
        self.assertEqual(self.backend.actions, [(ROOM_A, 22., 21.5), (ROOM_A, 21.5, 21.5)])

    def test_veto_reason_persists_without_a_write(self):
        cold(self.rows, ROOM_A)
        control = self.coordinator([ROOM_A])
        self.tick(control, 0)
        self.tick(control, 60)
        resumed = self.coordinator([ROOM_A])
        self.tick(resumed, 120)
        events = resumed.data["boost_policy_changes"]
        self.assertEqual([e["decision"]["action"] for e in events if e["zone"] == ROOM_A], ["inhibit"])
        self.assertEqual(self.backend.actions, [])
