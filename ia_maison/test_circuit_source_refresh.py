"""Bind true HA report timestamps without changing a temperature, goal or context."""
from contextlib import contextmanager
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import house_control as h
from test_house_control import iso


class CircuitSourceRefreshTest(unittest.TestCase):
    def setUp(self):
        self.now = 2_000_000_000
        self.room, self.sensor = "climate.lab_test_room", "sensor.lab_test_air"
        self.enterContext(patch.multiple(h, SALON=self.room, SALON_PROBE=self.sensor, DANFOSS={self.room: "select.lab_plan"}))
        self.rows = [{"entity_id": self.sensor, "state": "19.5", "attributes": {},
                      "last_updated": iso(self.now-30), "context": {"id":"lab-first"}}]
        self.calls = []
        self.context = "lab-first"

    @contextmanager
    def render(self, req, timeout):
        self.calls.append(req)
        response = [{"entity_id": self.sensor, "state": "19.5", "context": self.context,
                     "updated": self.rows[0]["last_updated"], "reported": iso(self.now)}]
        yield SimpleNamespace(geturl=lambda: h.ROOT+"/template", getcode=lambda:200,
                              read=lambda limit: json.dumps(response).encode())

    def test_opt_in_recovers_report_only_for_the_matching_state(self):
        opt = {self.room: self.sensor}
        h.refresh_room_reports(self.rows,self.now,"lab",self.render,ambient_sources=opt)
        self.assertEqual(self.rows[0]["last_reported"], iso(self.now))
        self.assertEqual(self.rows[0]["ia_report_source"], "ha_live_state")
        self.assertEqual(len(self.calls), 1)
        h.refresh_room_reports(self.rows,self.now,"lab",self.render,ambient_sources=opt)
        self.assertEqual(len(self.calls), 1)

    def test_later_context_cannot_lend_its_report_time_to_an_old_measurement(self):
        self.context = "lab-later"
        h.refresh_room_reports(self.rows,self.now,"lab",self.render,ambient_sources={self.room:self.sensor})
        self.assertEqual(len(self.calls), 1)
        self.assertNotIn("last_reported", self.rows[0])

    def test_unconfigured_sensor_is_not_requested(self):
        h.refresh_room_reports(self.rows,self.now,"lab",self.render)
        self.assertEqual(self.calls, [])
        self.assertNotIn("last_reported", self.rows[0])
