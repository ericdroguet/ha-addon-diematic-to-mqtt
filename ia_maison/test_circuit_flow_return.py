import unittest
from copy import deepcopy
from unittest.mock import Mock

import house_control as h
from test_circuit_c import CircuitFixture
from test_house_control import advance


class MissingFlowReturnTest(CircuitFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.start_trial()
        self.assertEqual(self.proof["zone_c_day"], 22.5)
        self.rows[h.FLOW]["state"] = "unavailable"

    def test_return_to_23_requires_readback_attributed_to_the_return(self):
        end = self.house.data["order"]["end"]
        self.proof.update(zone_c_pump="off", hot_water_pump="on")
        self.tick(47)
        after_end = int((end - self.origin) // 60) + 1
        self.tick(after_end)
        self.assertEqual(len(self.actions), 1)
        self.proof["zone_c_pump"] = "on"
        self.tick(after_end + 1)
        self.assertEqual(len(self.actions), 1)
        self.assertEqual(self.house.data["order"]["end"], end)
        self.proof["hot_water_pump"] = "off"
        self.tick(after_end + 2)
        step, restore = self.actions
        self.assertEqual((restore["before"], restore["target"], restore["owner"]),
                         (225, 230, step["id"]))
        self.assertEqual(self.house.data["phase"], "returning")
        self.apply_command()
        # The value is back at 23, but the cached attribution is still for the step.
        self.proof["zone_c_owners"]["day"] = step["id"]
        self.restart()
        self.tick(after_end + 3)
        self.assertEqual(self.house.data["phase"], "returning")
        self.proof["zone_c_owners"]["day"] = restore["id"]
        self.tick(after_end + 4)
        self.assertEqual(self.house.data["phase"], "idle")
        self.assertEqual(self.house.data["reason"], "repli_circuit_confirme")
        self.assertEqual(self.house.data["circuit_c"]["day"]["value"], 23)
        self.assertEqual(len(self.actions), 2)

    def test_manual_choice_at_same_value_on_final_reread_prevents_return(self):
        now = self.origin + 47 * 60
        advance(self.rows, now)
        latest = deepcopy(self.rows)
        latest[h.PROOF]["attributes"]["zone_c_owners"] = {}
        reread = Mock(return_value=latest)
        self.house.step(self.rows, {}, now, reread=reread, cycles=self.cycles)
        reread.assert_called_once_with()
        self.assertEqual(self.house.data["phase"], "attention")
        self.assertEqual(self.house.data["reason"], "programme_ou_propriete_circuit_modifie")
        self.assertEqual([cmd["target"] for cmd in self.actions], [225])
