import unittest

import house_control as h
from test_circuit_c import CircuitFixture
from test_house_control import Fake, cold


class CircuitDecisionTest(CircuitFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.local = Fake()
        self.backend.write = self.local.write
        self.backend.read_confirmation = self.local.read_confirmation
        self.voters = list(h.DANFOSS)[:3]

    def test_retained_reduction_reassesses_current_comfort_and_dispatches_local_action(self):
        self.start_trial()
        for minute in range(47, 137):
            self.tick(minute)
        retained = self.house.data["circuit_c"]["day"]["validated"]
        cold(self.rows, self.voters[0], 20.4)
        first = self.tick(137)["decision"]["adaptive_circuit"]
        self.assertEqual(first["last_trial_at"], retained["at"])
        self.assertEqual(first["comfort"], "a_reevaluer")
        for minute in range(138, 142):
            self.tick(minute)
        self.assertEqual(self.local.actions, [(self.voters[0], 22., 21.5)])
        self.assertEqual([cmd["target"] for cmd in self.actions], [225])

    def test_changed_context_with_fresh_common_deficit_can_raise_verified_step_again(self):
        for room in self.voters:
            cold(self.rows, room)
        self.proof.update(zone_c_target_temp=39.,zone_c_departure_temp=39.)
        for minute in range(46):
            self.tick(minute)
        self.assertEqual(self.actions[0]["target"], 235)
        self.apply_command()
        self.proof.update(zone_c_target_temp=40.5,zone_c_departure_temp=40.5)
        self.tick(46)
        for room in self.voters:
            cold(self.rows, room, 21.3)
        for minute in range(47, 137):
            self.tick(minute)
        self.assertEqual(self.house.data["circuit_c"]["day"]["value"], 23.5)
        self.rows[h.WILO+"consigne_bus_relative"]["state"] = "67"
        self.proof["ext_temp"] = 1.5
        for room in self.voters:
            cold(self.rows, room, 20.5)
        for minute in range(137, 182):
            self.tick(minute)
        self.assertEqual(len(self.actions), 1)
        decision = self.tick(182)["decision"]
        self.assertEqual(decision["reason"], "deficit_collectif_confirme")
        self.assertEqual([cmd["target"] for cmd in self.actions], [235, 240])
        self.assertEqual(self.actions[-1]["owner"], self.actions[0]["id"])
        self.assertEqual(self.local.actions, [])

    def test_comfort_can_be_reobserved_after_change_without_promoting_old_energy(self):
        self.start_trial()
        for minute in range(47, 137):
            self.tick(minute)
        self.rows[h.WILO+"consigne_bus_relative"]["state"] = "67"
        # Comfortable at target, with no margin for another reduction.
        for room in h.DANFOSS:
            self.rows[room]["attributes"]["current_temperature"] = 21.5
        self.assertEqual(self.tick(137)["decision"]["adaptive_circuit"]["comfort"], "a_reevaluer")
        for minute in range(138, 183):
            decision = self.tick(minute)["decision"]
        self.assertEqual(decision["adaptive_circuit"]["comfort"], "observe_dans_le_contexte_actuel")
        self.assertIsNone(decision["adaptive_circuit"]["energy"])
        self.assertEqual([cmd["target"] for cmd in self.actions], [225])

    def test_fresh_collective_vote_with_hot_water_preserves_available_local_correction(self):
        for room in self.voters:
            cold(self.rows, room)
        self.proof.update(zone_c_target_temp=42.,zone_c_departure_temp=42.,boiler_target_temp=73.)
        for minute in range(46):
            self.tick(minute)
        self.assertEqual(self.actions, [])
        self.proof.update(zone_c_target_temp=52.,zone_c_departure_temp=52.,boiler_target_temp=56.)
        decision = self.tick(46)["decision"]
        self.assertEqual(decision["adaptive_circuit"]["reason"], "correction_locale_prioritaire_eau_disponible")
        self.assertEqual(len(self.local.actions), 1)
        self.assertIn(self.local.actions[0][0], self.voters)
        self.assertEqual(self.actions, [])


class StableTargetAndWiloResumeTest(CircuitFixture, unittest.TestCase):
    def at_target(self):
        for room in h.DANFOSS:
            self.rows[room]["attributes"]["current_temperature"] = 21.5

    def test_lowering_at_stable_target_then_early_comfort_recovery(self):
        self.at_target()
        self.start_trial()
        self.assertTrue(self.house.data["order"]["stable_at_target"])
        room = next(r for r in h.DANFOSS if r != h.SALON)
        cold(self.rows, room, 21.3)
        for minute in range(47, 57):
            self.tick(minute)
        self.assertEqual(len(self.actions), 1)
        self.tick(57)
        self.assertEqual([cmd["target"] for cmd in self.actions], [225, 230])
        self.assertEqual(self.house.data["circuit_failure"], "confort_degrade")
        self.apply_command()
        self.tick(58)
        self.assertEqual(self.house.data["phase"], "idle")

    def test_no_lowering_on_a_room_cooling_toward_target(self):
        room = next(r for r in h.DANFOSS if r != h.SALON)
        self.at_target()
        self.rows[room]["attributes"]["current_temperature"] = 21.69
        for minute in range(43):
            self.tick(minute)
        self.rows[room]["attributes"]["current_temperature"] = 21.5
        for minute in range(43, 46):
            self.tick(minute)
        self.assertEqual(self.actions, [])

    def test_frozen_independent_probe_cannot_be_substituted_by_head_reports(self):
        from unittest.mock import patch
        from test_circuit_c import advance, iso
        for minute in range(31):
            self.tick(minute)
        frozen = self.rows[h.SALON_PROBE]["last_reported"]

        def update_except_probe(rows, now):
            advance(rows,now)
            rows[h.SALON_PROBE]["last_reported"] = frozen
            rows[h.SALON_PROBE]["last_updated"] = frozen

        with patch("test_circuit_c.advance", side_effect=update_except_probe):
            for minute in range(31, 46):
                reply = self.tick(minute)
        self.assertTrue(reply["decision"]["salon_probe"]["representative"])
        self.assertEqual(self.rows[h.SALON]["last_reported"], iso(self.origin+45*60))
        self.assertEqual(self.actions, [])

    def test_normal_stop_requires_distinct_modbus_flow_and_life_reports_at_restart(self):
        from test_circuit_c import advance, iso
        self.at_target()
        for minute in range(45):
            self.tick(minute)
        self.proof["zone_c_pump"] = "off"
        d = self.tick(45)["decision"]["adaptive_circuit"]
        self.assertEqual(d["reason"], "circulation_c_arretee_par_diematic")
        self.assertEqual(self.actions, [])
        self.proof["zone_c_pump"] = "on"
        d = self.tick(46)["decision"]["adaptive_circuit"]
        self.assertEqual(d["reason"], "reprise_wilo_en_attente")
        now = self.origin+47*60
        advance(self.rows,now)
        # New clock and poll, but the cached flow is still the previous report.
        self.rows[h.FLOW]["last_reported"] = iso(self.origin+46*60)
        self.rows[h.WILO+"compteur_vie_module"]["state"] = "22047"
        d = self.house.step(self.rows,{},now,cycles=self.cycles)["decision"]["adaptive_circuit"]
        self.assertEqual(d["reason"], "reprise_wilo_en_attente")
        d = self.tick(48)["decision"]["adaptive_circuit"]
        self.assertEqual(d["reason"], "attente_reference_confort_eau_et_cycles")
        self.assertEqual(self.actions, [])

    def test_demanded_circulation_with_missing_flow_is_not_a_normal_stop(self):
        self.tick(0)
        self.rows[h.FLOW]["state"] = "unavailable"
        d=self.tick(1)["decision"]["adaptive_circuit"]
        self.assertEqual(d["reason"], "distribution_circuit_c_non_confirmee")
        self.assertEqual(self.actions, [])
        self.rows[h.WILO+"code_defaut_wilo"]["state"] = "1"
        d=self.tick(2)["decision"]["adaptive_circuit"]
        self.assertEqual(d["reason"], "defaut_wilo_signale")

    def test_active_trial_does_not_extend_or_overwrite_manual_setting_on_normal_stop(self):
        self.start_trial()
        old_deadline=self.house.data["order"]["end"]
        self.proof["zone_c_pump"]="off"
        self.tick(47)
        self.assertIsNone(self.house.circuit_trial)
        self.assertEqual(self.house.data["order"]["end"],old_deadline)
        self.assertEqual([cmd["target"] for cmd in self.actions],[225])
        self.proof.update(zone_c_day=22.,zone_c_owners={})
        self.rows[h.DAY]["state"]="22"
        self.proof["zone_c_pump"]="on"
        self.tick(48)
        self.assertEqual(self.house.data["phase"],"attention")
        self.assertEqual([cmd["target"] for cmd in self.actions],[225])

    def test_frozen_salon_head_cannot_be_substituted_by_independent_probe(self):
        from unittest.mock import patch
        from test_circuit_c import advance
        for minute in range(31):
            self.tick(minute)
        frozen = self.rows[h.SALON]["last_reported"]

        def update_except_head(rows, now):
            advance(rows,now)
            rows[h.SALON]["last_reported"] = frozen
            rows[h.SALON]["last_updated"] = frozen

        with patch("test_circuit_c.advance", side_effect=update_except_head):
            for minute in range(31, 46):
                reply = self.tick(minute)
        self.assertTrue(reply["decision"]["salon_probe"]["representative"])
        self.assertTrue(reply["decision"]["salon_probe"]["agrees"])
        self.assertEqual(self.actions, [])

    def test_recovery_wait_blocks_new_trial_but_not_attributed_return_without_wilo(self):
        self.start_trial()
        self.proof["zone_c_pump"]="off"
        self.tick(47)
        self.assertEqual([cmd["target"] for cmd in self.actions],[225])
        self.proof["zone_c_pump"]="on"
        self.rows[h.FLOW]["state"]="unavailable"
        self.tick(48)
        self.assertEqual([cmd["target"] for cmd in self.actions],[225,230])
        self.apply_command()
        self.tick(49)
        self.assertEqual(self.house.data["phase"], "idle")
        self.assertEqual([cmd["target"] for cmd in self.actions],[225,230])

    def test_stop_seen_only_at_reread_survives_restart_and_requires_new_flow(self):
        from copy import deepcopy
        from test_circuit_c import advance, iso
        for minute in range(45):
            self.tick(minute)
        now = self.origin+45*60
        advance(self.rows,now)
        self.deliver_flow(now)
        self.rows[h.WILO+"compteur_vie_module"]["state"] = "22045"
        stopped = deepcopy(self.rows)
        stopped[h.PROOF]["attributes"]["zone_c_pump"] = "off"
        self.house.step(self.rows,{},now,reread=lambda:stopped,cycles=self.cycles)
        self.assertEqual(self.actions, [])
        self.assertTrue(self.house.data["wilo_recovery_pending"])
        self.restart()
        now += 60
        advance(self.rows, now)
        self.rows[h.FLOW]["last_reported"] = iso(now-60)
        reply = self.house.step(self.rows,{},now,cycles=self.cycles)
        self.assertEqual(reply["decision"]["adaptive_circuit"]["reason"], "reprise_wilo_en_attente")
        self.assertEqual(self.actions, [])
        reply = self.tick(47)
        self.assertEqual(reply["decision"]["adaptive_circuit"]["reason"], "reprise_wilo_en_attente")
        self.assertEqual(self.actions, [])
        reply = self.tick(48)
        self.assertEqual(reply["decision"]["adaptive_circuit"]["reason"], "attente_reference_confort_eau_et_cycles")
        self.assertFalse(self.house.data["wilo_recovery_pending"])
        self.assertEqual(self.actions, [])

    def test_rebound_to_target_while_cooling_is_not_stable(self):
        self.at_target()
        room = next(r for r in h.DANFOSS if r != h.SALON)
        for minute in range(46):
            self.rows[room]["attributes"]["current_temperature"] = (
                22.0 if 38<=minute<=40 else 21.5 + (45-minute)/10 if 41<=minute<=45 else 21.5)
            self.tick(minute)
        self.assertEqual(self.actions, [])

    def test_previously_configured_eve_cannot_silently_disappear_after_restart(self):
        from test_house_control import eve, iso
        eve(self.rows,t=self.origin,temp=22.)
        self.rows[h.EVE_PLAN]["attributes"]["next_event"]=iso(self.origin+9*3600)
        self.tick(0)
        self.assertTrue(self.house.data["circuit_eve_expected"])
        for eid in (h.EVE,h.LEAD,h.FOLLOWER,h.EVE_PLAN,h.EVE_ABSENT,h.EVE_COMFORT,h.EVE_AUTOMATION):
            self.rows.pop(eid,None)
        self.restart()
        for minute in range(1,48):
            d=self.tick(minute)["decision"]["adaptive_circuit"]
        self.assertIn(h.EVE,d["rooms_missing"])
        self.assertEqual(self.actions, [])

    def test_other_salon_source_cannot_extend_deficit_duration(self):
        from unittest.mock import patch
        from test_circuit_c import advance
        self.at_target()
        self.start_trial()
        for minute in range(47,60):
            self.tick(minute)
        self.auto_probe=False
        self.rows[h.SALON_PROBE]["state"]="21.3"
        self.tick(60)
        frozen=self.rows[h.SALON_PROBE]["last_reported"]

        def update_except_probe(rows,now):
            advance(rows,now)
            rows[h.SALON_PROBE]["last_reported"]=frozen
            rows[h.SALON_PROBE]["last_updated"]=frozen

        with patch("test_circuit_c.advance",side_effect=update_except_probe):
            for minute in range(61,74):
                self.tick(minute)
        self.assertEqual(self.house.data["phase"], "active")
        self.assertEqual([cmd["target"] for cmd in self.actions],[225])
        self.assertIsNone(self.house.data.get("circuit_failure"))
        self.tick(74)
        self.assertEqual(self.house.data["circuit_failure"],"confort_degrade")
        self.assertEqual([cmd["target"] for cmd in self.actions],[225,230])

    def test_does_not_retain_warm_enough_palier_with_new_unresolved_deficit(self):
        self.at_target()
        self.start_trial()
        self.fuel_per_hour=1.0
        for minute in range(47,134):
            self.tick(minute)
        room = next(r for r in h.DANFOSS if r != h.SALON)
        cold(self.rows,room,21.3)
        for minute in range(134,137):
            self.tick(minute)
        # 90 min have elapsed but a potentially real deficit is still unresolved.
        self.assertEqual(self.house.data["phase"],"active")
        self.assertEqual([cmd["target"] for cmd in self.actions],[225])
        self.assertFalse(self.house.data.get("circuit_c",{}).get("day",{}).get("validated"))
        # Shortened synthetic deadline: never convert unresolved evidence into a result.
        self.house.store(order={**self.house.data["order"],"end":self.origin+140*60})
        for minute in range(137,140):
            self.tick(minute)
        self.assertEqual([cmd["target"] for cmd in self.actions],[225,230])
        self.assertEqual(self.house.data["reason"],"confort_non_confirme_fin_essai")

    def test_still_fresh_but_frozen_independent_source_blocks_confirmation(self):
        from unittest.mock import patch
        from test_circuit_c import advance
        self.at_target()
        self.start_trial()
        self.fuel_per_hour=1.0
        for minute in range(47,120):
            self.tick(minute)
        frozen=self.rows[h.SALON_PROBE]["last_reported"]

        def update_except_probe(rows,now):
            advance(rows,now)
            rows[h.SALON_PROBE]["last_reported"]=frozen
            rows[h.SALON_PROBE]["last_updated"]=frozen

        self.house.store(order={**self.house.data["order"],"end":self.origin+138*60})
        with patch("test_circuit_c.advance", side_effect=update_except_probe):
            for minute in range(120,138):
                self.tick(minute)
        self.assertEqual([cmd["target"] for cmd in self.actions],[225,230])
        self.assertEqual(self.house.data["reason"],"confort_non_confirme_fin_essai")
