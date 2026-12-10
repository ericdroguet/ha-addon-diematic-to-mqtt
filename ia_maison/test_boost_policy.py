"""Integration boundaries between local boost advice and the existing actuator policy."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import house_control as h
from test_boost_fixtures import (
    ROOM_A, ROOM_B, ROOM_C, ROOM_E, CircuitFixture, Fake, T, add_paired_room, cold,
    iso, snapshot, use_synthetic_entities,
)


def advice(action, minutes, previous=20):
    return {"action":action, "minutes":minutes, "previous_minutes":previous,
            "reason":"motif_" + action, "pairs":2}


class BoostPolicyTest(unittest.TestCase):
    def setUp(self):
        use_synthetic_entities(self)
        self.rows = snapshot()
        self.decision = h.Decision()

    def plan(self, policy, **kwargs):
        return self.decision.run(self.rows, {}, T, recommend_boost=lambda report, zone: policy, **kwargs)

    def test_learned_veto_yields_to_another_eligible_room(self):
        cold(self.rows, ROOM_A, 19.5)
        cold(self.rows, ROOM_B, 20.1)
        policies = {ROOM_A:advice("avoid", 0), ROOM_B:advice("shorten", 16)}
        decision = self.decision.run(self.rows, {}, T, recommend_boost=lambda report, zone: policies[zone])
        order = decision["order"]
        self.assertEqual(order["zone"], ROOM_B)
        self.assertEqual(order["want"], 22.0)
        self.assertEqual(order["end"], T + 16 * 60)
        self.assertEqual(order["boost_policy"], policies[ROOM_B])
        self.assertEqual(decision["deferred"][ROOM_A], policies[ROOM_A]["reason"])

    def test_comparable_earlier_failure_still_precedes_recommendation(self):
        cold(self.rows, ROOM_A)
        cold(self.rows, ROOM_B)
        failure = {"result":"defavorable", "goal":21.5, "at":T-60, "outside":4.5,
                   "supply":52, "comfort_context":h.boost_context(self.rows,ROOM_A,{},T)}
        advise = Mock(return_value=advice("normal",20))
        decision = self.decision.run(self.rows, {}, T, learning={h.trial_key(ROOM_A,22):failure},
                                     recommend_boost=advise)
        self.assertEqual(decision["order"]["zone"], ROOM_B)
        self.assertEqual(decision["room_decisions"][ROOM_A], "essai_precedent_defavorable")
        self.assertEqual([call.args[1] for call in advise.call_args_list], [ROOM_B])

    def test_eve_shorter_duration_preserves_pair_and_original_setpoint_step(self):
        add_paired_room(self.rows)
        order = self.plan(advice("shorten", 16))["order"]
        self.assertEqual(order["eid"], h.LEAD)
        self.assertEqual(set(order["refs"]), {h.LEAD,h.FOLLOWER})
        self.assertEqual(order["want"]-order["before"], .5)
        self.assertEqual(order["end"], T+16*60)

    def test_lengthening_requires_time_for_the_whole_adjustment_and_handback(self):
        add_paired_room(self.rows)
        for seconds_to_end, expected, action in ((19*60,18,"lengthen"), (19*60-1,16,"normal")):
            with self.subTest(seconds_to_end=seconds_to_end):
                self.rows[h.EVE_PLAN]["attributes"]["next_event"] = iso(T + seconds_to_end)
                order = self.plan(advice("lengthen", 18, previous=16))["order"]
                self.assertEqual(order["boost_policy"]["action"], action)
                self.assertEqual(order["end"], T + expected*60)
                if action == "normal":
                    self.assertEqual(order["boost_policy"]["reason"], "marge_de_creneau_insuffisante_pour_allonger")
                    self.assertEqual(order["boost_policy"]["model_reason"], "motif_lengthen")

    def test_schedule_shortening_is_distinct_from_a_prescribed_duration(self):
        add_paired_room(self.rows)
        self.rows[h.EVE_PLAN]["attributes"]["next_event"] = iso(T + 10*60)
        order = self.plan(advice("normal", 20))["order"]
        self.assertEqual(order["boost_policy"]["minutes"], 20)
        self.assertEqual(order["end"], T + 9*60)

    def test_advice_at_duration_ceiling_cannot_raise_setpoint_or_extend_deadline(self):
        cold(self.rows, ROOM_B)
        self.rows[ROOM_B]["attributes"].update(temperature=23., at_home_setpoint=23.)
        order = self.plan(advice("lengthen", 22))["order"]
        self.assertEqual(order["end"], T + 20*60)
        self.assertEqual(order["want"], 23.5)
        self.assertEqual(order["boost_policy"]["reason"], "duree_maximale_du_boost_atteinte")

    def test_learning_cannot_open_an_unsolicited_local_trial(self):
        advise = Mock(side_effect=AssertionError("room did not qualify for a boost"))
        decision = self.decision.run(self.rows, {}, T, recommend_boost=advise)
        self.assertIsNone(decision["order"])
        advise.assert_not_called()

    def test_deferred_boost_cannot_free_another_actuator_for_a_new_circuit_trial(self):
        cold(self.rows, ROOM_B)
        tmp = self.enterContext(TemporaryDirectory())
        house = h.Coordinator(Path(tmp) / "house.json", Fake(), adaptive_c=True)

        def propose_circuit(energy_return):
            def propose(rows, report, now, record):
                report.update(duty="Circuit C", reason="palier",
                              adaptive_circuit={"reason":"palier"},
                              order={"eid":h.DAY, "energy_return":energy_return})
            return propose

        with patch.object(house, "boost_context", return_value={"zone":ROOM_B}), \
             patch.object(h.boost_learning, "recommend", return_value=advice("avoid",0)):
            for energy_return in (False, True):
                with self.subTest(energy_return=energy_return), \
                     patch.object(house, "plan_circuit", side_effect=propose_circuit(energy_return)):
                    report = house.plan(self.rows, {}, T, record=False)
                    if energy_return:
                        self.assertTrue(report["order"]["energy_return"])
                    else:
                        self.assertIsNone(report["order"])
                        self.assertEqual(report["reason"], "boosts_locaux_suspendus")


class BoostRecoveryRestrictionTest(CircuitFixture, unittest.TestCase):
    def start_limit(self, action="avoid", minutes=0):
        self.house.enabled = False
        self.gains = (False, "volet_ouvert")
        provider = lambda zone, clean, now, rows: self.gains
        self.house.room_gains = provider
        self.rows[ROOM_A]["attributes"].update(current_temperature=20.1, hvac_action="idle")
        for minute in range(12):
            self.tick(minute)
        cold(self.rows, ROOM_A, 20.1)
        with patch.object(h.boost_learning, "recommend", return_value=advice(action,minutes)):
            reply = self.tick(12)
        saved = self.house.data["boost_restrictions"][ROOM_A]
        self.assertRegex(saved["signature"], r"^[0-9a-f]{64}$")
        self.assertNotIn("boost_restrictions", reply["session"])
        self.restart(room_gains=provider)
        self.house.enabled = False
        return saved

    def test_unknown_gains_do_not_erase_cap_or_authorise_a_boost(self):
        self.start_limit("shorten",16)
        self.gains = (True, "occultation_inconnue")
        reply = self.tick(13)
        self.assertEqual(reply["decision"]["boost_policies"][ROOM_A]["action"], "avoid")
        self.assertEqual(self.house.data["boost_restrictions"][ROOM_A]["minutes"], 16)
        self.gains = (False, "volet_ouvert")
        reply = self.tick(14)
        self.assertEqual(reply["decision"]["boost_policies"][ROOM_A]["minutes"], 16)
        self.gains = (False, "volet_ferme")
        reply = self.tick(15)
        self.assertEqual(reply["decision"]["boost_policies"][ROOM_A]["minutes"], 20)
        self.assertNotIn(ROOM_A, self.house.data["boost_restrictions"])

    def test_changed_schedule_frees_the_room(self):
        self.start_limit()
        self.rows[ROOM_A]["attributes"]["schedule"] = {day:["06:00-21:30"] for day in h.DAYS}
        reply = self.tick(13)
        self.assertEqual(reply["decision"]["boost_policies"][ROOM_A]["action"], "normal")
        self.assertNotIn(ROOM_A, self.house.data["boost_restrictions"])

    def test_same_hours_on_another_day_are_a_new_slot(self):
        self.start_limit()
        reply = self.tick(24*60+13)
        self.assertEqual(reply["decision"]["boost_policies"][ROOM_A]["action"], "normal")
        self.assertNotIn(ROOM_A, self.house.data["boost_restrictions"])

    def test_malformed_optional_limits_do_not_interrupt_decisions(self):
        valid = self.start_limit()
        for minute,(key,value) in enumerate((
                ("since", str(valid["since"])), ("until", True), ("minutes", "0"), ("goal", "21.5"),
                ("pairs", -1), ("signature", "missing-hash")), start=13):
            with self.subTest(field=key):
                self.house.store(boost_restrictions={ROOM_A:{**valid,key:value}})
                reply = self.tick(minute)
                self.assertIsNone(reply["error"])
                self.assertEqual(reply["decision"]["boost_policies"][ROOM_A]["action"], "normal")
                self.assertNotIn(ROOM_A, self.house.data["boost_restrictions"])


class BoostPolicyAndCircuitTest(CircuitFixture, unittest.TestCase):
    def test_hot_water_and_four_cold_rooms_do_not_turn_last_local_veto_into_circuit_order(self):
        failed = (ROOM_A, ROOM_B, ROOM_C)
        candidate = ROOM_E
        for zone in (*failed, candidate):
            cold(self.rows, zone)
        # Three earlier adverse results would permit the adaptive C rise in
        # this setting if the fourth room had no admissible local correction.
        self.house.store(learning={h.trial_key(zone,22.):{
            "result":"defavorable", "goal":21.5, "at":T-60, "outside":4.5, "supply":52,
            "sunlight":"faible", "comfort_context":h.boost_context(self.rows,zone,{},T)
        } for zone in failed})
        local = Fake()
        self.backend.write = local.write
        self.backend.read_confirmation = local.read_confirmation
        with patch.object(h.boost_learning, "recommend", return_value=advice("avoid",0)):
            for minute in range(46):
                reply = self.tick(minute)
        decision = reply["decision"]
        self.assertEqual(decision["adaptive_circuit"]["reason"], "aucun_palier_de_substitution_au_boost_local")
        self.assertEqual(decision["room_decisions"][candidate], "motif_avoid")
        self.assertEqual(self.actions, [])
        self.assertEqual(local.actions, [])
        with patch.object(h.boost_learning, "recommend", return_value=advice("shorten",16)):
            self.tick(46)
        self.assertEqual(local.actions, [(candidate,22.,21.5)])
        self.assertEqual(self.actions, [])


if __name__ == "__main__":
    unittest.main()
