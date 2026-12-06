"""Deferred energy decisions using the real coordinator and a simulated bridge."""
import unittest

import circuit_c
from test_circuit_c import CircuitFixture, SCHEDULE, iso


class DeferredEnergyTest(CircuitFixture, unittest.TestCase):
    def retain_without_after_cycles(self):
        self.start_trial()
        self.cycle_context = "mixed"
        for minute in range(47, 226):
            self.tick(minute)
        self.assertEqual(self.result()["energy"], "provisoire")
        self.cycle_context = "heating_only"

    def result(self):
        return self.house.data["circuit_c"]["day"]["validated"]

    def test_late_adverse_energy_reverses_one_owned_step_and_remembers(self):
        self.retain_without_after_cycles()
        self.fuel_per_hour = 1.8
        self.on_s = 180
        for minute in range(226, 252):
            self.tick(minute)
        self.assertEqual(self.result()["energy"], "defavorable")
        self.assertEqual([cmd["target"] for cmd in self.actions], [225, 230])
        self.assertEqual(self.actions[1]["owner"], self.actions[0]["id"])
        self.assertEqual(self.house.data["phase"], "returning")
        self.apply_command()
        self.tick(252)
        self.assertEqual(self.house.data["reason"], "repli_circuit_confirme")
        self.assertEqual(self.house.data["circuit_c"]["day"]["value"], 23.)
        self.restart()
        for minute in range(253, 450):
            self.tick(minute)
        self.assertEqual(len(self.actions), 2)
        self.assertEqual(self.house.data["circuit_c"]["day"]["failures"][0]["reason"],
                         "energie_defavorable_differee")

    def test_external_change_between_verdict_and_correction_is_preserved(self):
        self.retain_without_after_cycles()
        self.fuel_per_hour = 1.8
        for minute in range(226, 251):
            self.tick(minute)
        self.assertEqual(self.result()["energy"], "defavorable")
        self.proof["zone_c_owners"] = {}
        self.tick(251)
        self.assertEqual(len(self.actions), 1)

    def test_passive_comparison_ends_on_local_session_and_ignores_changed_targets(self):
        self.retain_without_after_cycles()
        self.house.data["phase"] = "active"
        self.house.data["order"] = {"eid":"climate.entree"}
        self.house.record_circuit_comparison(self.rows, self.origin + 226*60)
        self.assertEqual(self.result()["energy"], "non_concluant")
        self.assertEqual(self.result()["comparison_reason"], "autre_session_de_regulation")
        cycle = self.cycles[0]
        self.assertEqual(circuit_c.compared_cycles([{**cycle,"room_target_changes":1}],
                         cycle["start"], cycle["next_start"], cycle["observed_means"]["outdoor"]), [])

    def test_completed_cycle_reveals_an_unobserved_room_override(self):
        self.retain_without_after_cycles()
        self.tick(226)
        self.cycles[-1]["room_target_changes"] = 1
        self.tick(227)
        self.assertEqual(self.result()["comparison_reason"], "consignes_locales_modifiees")
        self.assertEqual(self.result()["energy"], "non_concluant")
        self.assertEqual(len(self.actions), 1)

    def test_incomplete_before_reference_expires_then_requires_new_measured_reference(self):
        self.cycle_context = "mixed"
        self.rows[SCHEDULE]["attributes"]["next_event"] = iso(self.origin + 20*3600)
        for minute in range(181):
            self.tick(minute)
        self.assertEqual(len(self.actions), 1)
        self.apply_command()
        self.tick(181)
        self.cycle_context = "heating_only"
        for minute in range(182, 542):
            self.tick(minute)
        self.assertEqual(self.result()["energy"], "non_concluant")
        self.assertTrue(self.result()["comparison_complete"])
        self.assertEqual(self.result()["cycles_avant"]["cycles"], 0)
        self.assertEqual(len(self.actions), 1)
        # Later cycles at the retained setting form a new baseline, never a
        # retroactive estimate of the missing energy at the previous setting.
        for minute in range(542, 587):
            self.tick(minute)
        self.assertEqual([cmd["target"] for cmd in self.actions], [225, 220])
