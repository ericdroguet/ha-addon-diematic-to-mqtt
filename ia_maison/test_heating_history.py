from pathlib import Path
import json
import tempfile
import unittest

import heating_history as history


def frame(now, temperature=21, *, report=None, target=21, reason="observing", source="room_probe", present=True):
    stamp = now if report is None else report
    return {"at": now, "rooms": [{"room": "piece_a"}],
            "decision": {"action": "observe", "reason": reason}, "samples": [
                {"id": key, "room": "piece_a", "at": stamp, "unit": "°C", "value": value,
                 "origin": "measured", "source": src}
                for key, value, src in (("room_temperature", temperature, source),
                                        ("room_target", target, "thermostatic_head")) if present]}


class HeatingHistoryTest(unittest.TestCase):
    def test_short_changes_to_setpoint_and_result_survive_compression(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"heating.sqlite3"
            for at, target, result in [(100, 21.5, None), (120, 22., None),
                                       (140, 22., "indetermine"), (150, 22., "indetermine")]:
                row = frame(at)
                row["decision"].update(local=True, room="Séjour", target_c=target, evaluation=result)
                history.record(path, row)
            self.assertEqual([row["at"] for row in history.local_events(path)["events"]], [100, 120, 140])

    def test_degree_hours_use_measured_brackets_and_do_not_integrate_a_source_switch(self):
        records = [frame(100, 20), frame(400, 22), frame(700, 22, report=400),
                   frame(1000, 22, source="thermostatic_head"), frame(1300, present=False),
                   frame(1600, present=False)]
        metrics = history.with_comfort(records)[-1]["energy"]
        self.assertAlmostEqual(metrics["excess_degree_hours"]["value"], 0.0208, places=4)
        self.assertAlmostEqual(metrics["deficit_degree_hours"]["value"], 0.0208, places=4)
        self.assertEqual(metrics["observed_duration"]["value"], 300)
        self.assertEqual(metrics["unknown_duration"]["value"], 1200)

    def test_programme_change_and_future_measurement_reduce_coverage(self):
        for end in [frame(400,22,target=22), frame(400,22,report=405)]:
            metrics = history.with_comfort([frame(100), end])[-1]["energy"]
            self.assertNotIn("excess_degree_hours", metrics)
            self.assertEqual(metrics["unknown_duration"]["value"], 300)

    def test_only_continuous_estimated_counter_can_produce_estimated_fuel(self):
        def capture(at, litres):
            return {"at": at, "energy": {"measured_litres": None}, "samples": [{
                "id": "fuel_estimated_total", "unit": "L", "origin": "estimated", "at": at, "value": litres}]}
        series = history.with_fuel([capture(100, 40), capture(400, 40.1), capture(700, 2)])
        self.assertEqual(series[1]["energy"]["estimated_litres"]["value"], .1)
        self.assertIsNone(series[1]["energy"]["measured_litres"])
        self.assertIsNone(series[2]["energy"]["estimated_litres"])
        self.assertIsNone(history.with_fuel([capture(100, 3), capture(800, 4)])[-1]["energy"]["estimated_litres"])

    def test_persistent_read_only_timeline_honours_known_time_and_keeps_transitions(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"heating.sqlite3"
            self.assertIsNone(history.local_events(path))
            self.assertFalse(path.exists())
            for event in [frame(100), frame(150), frame(170, reason="manual"), frame(169), frame(490)]:
                history.record(path, event)
            original = path.read_bytes()
            for at, expected in [(99, []), (167, [100]), (175,[100,170]), (520,[100,170,490])]:
                actual = history.local_events(path, as_of=at)
                self.assertEqual([row["at"] for row in actual["events"]], expected)
            self.assertEqual(path.read_bytes(),original)

    def test_application_loop_exposes_scoped_real_decisions_and_sensor_points(self):
        from test_circuit_ambient_main import CircuitAmbientMainTest
        import heating_dashboard_http as http
        case = CircuitAmbientMainTest()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.replay("cold_after", minutes=75)
        code, body, _ = http.get_journal("/api/v3/heating-journal?mode=local", case.root, case.now)
        self.assertEqual(code, 200)
        doc = json.loads(body)
        self.assertEqual(doc["mode"], "local")
        self.assertTrue(doc["rooms"])
        curves = {s["id"] for s in doc["curves"]}
        self.assertTrue({"room_target","room_temperature","flow_target","flow_temperature"} <= curves)
        reasons = {event["reason"] for event in doc["timeline"]}
        self.assertIn("palier_circuit_confirme_modbus", reasons)
        self.assertIn("repli_circuit_confirme", reasons)
        self.assertEqual([cmd["target"] for cmd in case.actions], [225, 230])
        self.assertNotIn(b"lab-token",body)
