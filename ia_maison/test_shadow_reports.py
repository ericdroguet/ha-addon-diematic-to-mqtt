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
