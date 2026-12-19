import json
import unittest
from contextlib import contextmanager
from types import SimpleNamespace

import app
import house_control as h
from shadow_autonomy import AutonomousReplay
from test_circuit_c import CircuitFixture, SCHEDULE, iso


class PublicationTest(CircuitFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.house = AutonomousReplay(self.path.parent, SCHEDULE)
        self.house.activate(self.origin)
        self.eid = next(e for e in h.DANFOSS if e != h.SALON)
        self.actions = self.house.backend.commands
        self.original = self.deliver_flow
        self.deliver_flow = self.publish
        self.omit = set()
        self.freeze = False
        self.calls = 0

    def publish(self, now):
        self.original(now)
        minute = int((now-self.origin)/60)
        for eid in h.DANFOSS:
            t = self.origin if self.freeze and eid == self.eid else self.origin+300*(minute//5)
            self.rows[eid]["last_reported"] = iso(t)
        if minute in self.omit:
            self.rows[self.eid].pop("last_reported")
            self.rows[self.eid]["last_updated"] = iso(now)

    def simulate(self, end):
        for minute in range(end+1):
            self.tick(minute)
            self.assertIsNone(self.house.error)
            if self.actions:
                return minute

    def test_constant_temperatures_renewed_every_five_minutes(self):
        self.assertEqual(self.simulate(70), 55)
        self.assertEqual(self.actions[0]["target"], 225)
        self.assertEqual(self.house.explanation["publications"][self.eid]["reports"], 4)

    def test_frozen_clock_is_not_a_renewal(self):
        self.freeze = True
        self.assertIsNone(self.simulate(70))
        self.assertEqual(self.house.explanation["publications"][self.eid]["issue"], "stale_report")

    def test_one_missing_publication(self):
        self.omit.add(49)
        minute = self.simulate(105)
        self.assertEqual(minute, 65, self.house.explanation)
        self.assertEqual(self.house.explanation["unknown_s"], 120)

    @contextmanager
    def render(self, request, timeout):
        self.calls += 1
        yield SimpleNamespace(geturl=lambda:h.ROOT+"/template", getcode=lambda:200,
                              read=lambda n:json.dumps(self.reports).encode())

    def recover(self):
        h.refresh_room_reports(list(self.rows.values()), self.origin+300, "lab", self.render,
                               ambient_sources={h.SALON:h.SALON}, valeric_danfoss=True)

    def strip(self):
        self.reports = []
        for eid in h.DANFOSS:
            row = self.rows[eid]
            del row["last_reported"]
            self.reports.append(dict(entity_id=eid, context=h.ctx(row), state=row["state"],
                                     updated=iso(self.origin), reported=iso(self.origin+299)))

    def test_one_cache_read_for_all_recent_states_and_precise_archive(self):
        self.strip()
        self.recover()
        self.recover()
        self.assertEqual(self.calls, 1)
        cleaned = app.clean(list(self.rows.values()), self.origin+300)
        for eid in h.DANFOSS:
            self.assertEqual(cleaned[eid]["report_source"], "ha_live_state")
            self.assertEqual(cleaned[eid]["reported_at"], self.origin+299)
            self.assertEqual(cleaned[eid]["updated_at"], self.origin)

    def test_reject_duplicate_future_and_wrong_context(self):
        self.strip()
        self.reports.append(self.reports[0])
        self.reports[1]["context"] = "changed"
        self.reports[2]["reported"] = iso(self.origin+301)
        self.recover()
        for r in self.reports[:3]:
            self.assertNotIn("last_reported", self.rows[r["entity_id"]])

    def test_loss_just_before_departure_requires_requalification(self):
        self.omit.add(54)
        self.assertEqual(self.simulate(110), 70)
        self.assertEqual(self.house.explanation["unknown_s"], 120)

    def test_last_reread_cannot_use_update_fallback(self):
        from copy import deepcopy
        step = self.house.step
        def reread():
            rows = deepcopy(self.rows)
            rows[self.eid].pop("last_reported")
            rows[self.eid]["last_updated"] = iso(self.last_tick)
            return rows
        self.house.step = lambda *a, **kw: step(*a, **kw, reread=reread)
        self.assertIsNone(self.simulate(60))
        self.assertEqual(self.house.last["dispatch_blocker"], "decision_circuit_modifiee_a_la_relecture")

    def test_conflicting_temperature_on_same_report(self):
        self.simulate(20)
        self.rows[self.eid]["attributes"]["current_temperature"] += .2
        self.tick(21)
        self.assertEqual(self.house.explanation["publications"][self.eid]["issue"], "conflicting_duplicate")

    def new_replay(self, key):
        directory = self.path.parent/key
        directory.mkdir()
        self.house = AutonomousReplay(directory, SCHEDULE)
        self.house.activate(self.origin)
        self.actions = self.house.backend.commands
        self.rows[self.eid]["last_updated"] = iso(self.origin)
        self.cycles.clear()

    def test_loss_on_every_minute_of_the_publication_period(self):
        for missing in range(50, 56):
            with self.subTest(missing=missing):
                self.new_replay(str(missing))
                self.omit = {missing}
                recovery = 60 if missing == 55 else 55
                self.assertEqual(self.simulate(110), recovery+15)
                evidence = self.house.explanation
                self.assertEqual(evidence["unknown_s"], (recovery-missing+1)*60)
                self.assertEqual(evidence["fresh_remaining_s"], 0)
                self.assertEqual(evidence["gaps"], 1)
                self.assertEqual(self.actions[0]["target"], 225)
                for cycle in self.house.circuit_cycles:
                    self.assertTrue(cycle["next_start"] <= self.origin+(missing-1)*60
                                    or cycle["start"] >= self.origin+recovery*60)

    def test_wait_does_not_move_the_fault_time(self):
        self.omit.add(55)
        self.assertIsNone(self.simulate(59))
        self.assertEqual(self.house.publications.floor[self.eid], self.origin+55*60)
        self.assertEqual(len(self.house.reference.samples), 45)
        self.assertEqual(self.house.explanation["publications"][self.eid]["reports"], 0)
        self.tick(60)
        self.assertEqual(self.house.explanation["publications"][self.eid]["reports"], 1)
        self.assertEqual(self.house.explanation["fresh_remaining_s"], 900)
        self.assertFalse(self.actions)

    def test_cached_clock_slightly_before_or_after_poll(self):
        for offset, missing, recovery in ((-5,55,60), (5,51,56), (5,55,56)):
            with self.subTest(offset=offset, missing=missing):
                self.new_replay(f"{missing}-{offset}")
                self.omit = {missing}

                def shifted(now):
                    self.publish(now)
                    if "last_reported" in self.rows[self.eid]:
                        at = self.origin+300*((now-self.origin-offset)//300)+offset
                        self.rows[self.eid]["last_reported"] = iso(max(self.origin, at))

                self.deliver_flow = shifted
                self.assertEqual(self.simulate(115), recovery+15)
                self.assertEqual(self.house.explanation["unknown_s"], (recovery-missing+1)*60)

    def test_icon_requires_a_new_native_pair_and_then_fresh_window(self):
        self.eid = h.SALON
        self.omit.add(55)
        self.assertIsNone(self.simulate(69))
        self.assertEqual(self.house.explanation["reason"], "requalification_icon")
        self.tick(70)
        self.assertEqual(self.house.explanation["unknown_s"], 16*60)
        self.assertEqual(self.house.explanation["fresh_remaining_s"], 15*60)
        for minute in range(71, 85):
            self.tick(minute)
        self.assertFalse(self.actions)
        self.tick(85)
        self.assertEqual([cmd["target"] for cmd in self.actions], [225])

    def test_late_recovery_discards_old_segment(self):
        self.omit = set(range(54, 60))
        self.assertEqual(self.simulate(115), 105)
        self.assertEqual(self.house.explanation["unknown_s"], 0)

    def test_transient_manual_mode_while_waiting_discards_old_segment(self):
        self.omit.add(55)
        self.assertIsNone(self.simulate(55))
        self.rows[h.DANFOSS[self.eid]]["state"] = "manual"
        self.tick(56)
        self.assertFalse(self.house.reference.samples)
        self.rows[h.DANFOSS[self.eid]]["state"] = "schedule"
        for minute in range(57,105):
            self.tick(minute)
        self.assertFalse(self.actions)

    def test_torn_snapshot_with_changed_temperature_is_not_a_cached_reading(self):
        self.omit.add(51)
        self.assertIsNone(self.simulate(51))
        self.rows[self.eid]["attributes"]["current_temperature"] += .2
        self.tick(52)
        self.assertEqual(self.house.explanation["publications"][self.eid]["issue"], "invalid_last_updated")
        self.assertFalse(self.house.reference.samples)
