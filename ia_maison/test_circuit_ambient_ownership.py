"""Run the circuit add-on with a synthetic bridge and publication streams."""
import json
import unittest

import test_circuit_ambient_main as main_replay


class AmbientOwnershipTest(unittest.TestCase):
    def setUp(self):
        self.sim = main_replay.CircuitAmbientMainTest()
        self.addCleanup(self.sim.doCleanups)
        self.sim.setUp()

    def replay(self, change, minutes):
        read = self.sim.read_states

        def read_changed_states():
            raw = read()
            change(self.sim.rows[main_replay.h.SALON_PROBE])
            return raw

        self.sim.read_states = read_changed_states
        return self.sim.replay("warm", minutes=minutes)

    def test_cold_after_second_descent_preserves_parent_ownership_on_return(self):
        def cold_after_second_step(row):
            if any(cmd["target"] == 220 for cmd in self.sim.applied):
                row["state"] = "21.1"

        self.replay(cold_after_second_step, 265)
        applied = self.sim.applied
        self.assertEqual([(c["before"], c["target"]) for c in applied],
                         [(230, 225), (225, 220), (220, 225), (225, 230)])
        self.assertEqual(applied, self.sim.actions)
        self.assertIsNone(applied[0]["owner"])
        self.assertEqual([cmd["owner"] for cmd in applied[1:]], [cmd["id"] for cmd in applied[:-1]])
        journal = json.loads((self.sim.root/"house_control.json").read_text())
        self.assertEqual((journal["phase"], journal["circuit_c"]["day"]["value"]), ("idle", 23.))
        self.assertNotIn("retained_comfort", journal["circuit_c"]["day"])

    def test_fahrenheit_report_cannot_be_evaluated_as_degrees_celsius(self):
        def fahrenheit(row):
            # 21.5 F is below freezing, despite 21.5 being a plausible Celsius value.
            row["attributes"]["unit_of_measurement"] = "°F"

        view = self.replay(fahrenheit, 62)
        self.assertEqual(self.sim.actions, [])
        self.assertEqual(self.sim.proof["zone_c_day"], 23.)
        self.assertNotEqual(view["decision"]["adaptive_circuit"]["ambient_source_status"], "confirmee")

    def replay_cold_night(self, *, manual):
        night_polls = []
        first_morning = []

        def change_regime(row):
            if not self.sim.retained_seen:
                return
            row["state"] = "21.1"
            night = self.sim.minute <= 156
            self.sim.proof["zone_c_native_regime"] = "night" if night else "day"
            self.sim.rows[main_replay.lab.CIRCUIT_MODE]["state"] = "PERM NUIT" if night else "PERM JOUR"
            self.sim.rows[main_replay.SCHEDULE]["state"] = "off" if night else "on"
            if night:
                night_polls.append(self.sim.minute)
                if manual:
                    self.sim.change_at_bridge()
            elif not first_morning:
                first_morning.append([cmd["target"] for cmd in self.sim.actions])

        view = self.replay(change_regime, 185)
        self.assertTrue(night_polls)
        self.assertEqual(first_morning, [[225]])
        return view

    def test_daytime_return_waits_out_native_night_and_rechecks_owner(self):
        self.replay_cold_night(manual=False)
        self.assertEqual([cmd["target"] for cmd in self.sim.applied], [225, 230])
        self.assertEqual(self.sim.applied, self.sim.actions)
        self.assertEqual(self.sim.applied[1]["owner"], self.sim.applied[0]["id"])

    def test_manual_day_setting_entered_during_night_survives_next_morning(self):
        self.replay_cold_night(manual=True)
        self.assertEqual([cmd["target"] for cmd in self.sim.actions], [225])
        self.assertEqual(self.sim.proof["zone_c_day"], 24.)
        self.assertNotIn("day", self.sim.proof["zone_c_owners"])
