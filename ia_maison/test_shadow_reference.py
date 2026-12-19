import unittest
from shadow_memory import TrialMemory
from circuit_shadow import Reference
from test_circuit_c import CircuitFixture

class Replay(CircuitFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.memory_path = self.path.with_name("trials.sqlite")
        self.open_memory()
        self.results = {}
        self.losses = {15}
        original = self.house.plan_circuit
        def observe(rows, report, now, record, **kwargs):
            before = dict(report)
            original(rows, report, now, record, **kwargs)
            if record and not kwargs.get("return_only"):
                minute = int((now-self.origin)/60)
                self.results[minute] = self.ref.compare(
                    self.house, rows, before, now, planner_reason=report["adaptive_circuit"]["reason"])
        self.house.plan_circuit = observe

    def open_memory(self):
        memory = TrialMemory(self.memory_path)
        self.addCleanup(memory.close)
        self.ref = Reference(memory=memory)

    def deliver_flow(self, acquired_at, **kwargs):
        if (acquired_at-self.origin)/60 in self.losses:
            self.rows.pop("sensor.wilo_circuit_c_preuve_debit", None)
        else:
            super().deliver_flow(acquired_at, **kwargs)

    def test_short_loss(self):
        for minute in range(50):
            self.tick(minute)
        self.assertFalse(self.actions)
        self.assertEqual(min(m for m,r in self.results.items() if r["candidate"]),48)
        self.assertIsNone(self.results[45]["candidate"])
        self.assertEqual(self.results[49]["candidate"], 22.5)
        self.assertEqual(self.results[49]["unknown_s"], 180)
        for minute in range(50, 62):
            self.tick(minute)
        self.assertFalse(self.actions)
        self.tick(62)
        self.assertEqual([a["target"] for a in self.actions], [225])

    def test_long_loss(self):
        self.losses = set(range(15, 23))
        for minute in range(50):
            self.tick(minute)
        self.assertIsNone(self.results[49]["candidate"])
        self.assertLess(self.results[49]["observed_s"], 1800)

    def test_recent_loss(self):
        self.losses = {42}
        for minute in range(50):
            self.tick(minute)
        self.assertIsNone(self.results[42]["candidate"])
        self.assertEqual(self.results[49]["reason"], "quinze_minutes_fraiches_requises")

    def test_no_loss(self):
        self.losses = set()
        for minute in range(46):
            self.tick(minute)
        self.assertEqual(self.results[45]["candidate"], 22.5)
        self.assertEqual([a["target"] for a in self.actions], [225])

    def test_change_during_interruption(self):
        for minute in range(50):
            if minute == 15:
                self.proof["ext_temp"] += 3
            self.tick(minute)
        self.assertIsNone(self.results[49]["candidate"])

    def test_multiple_interruptions(self):
        self.losses = {15, 25}
        for minute in range(50):
            self.tick(minute)
        self.assertIsNone(self.results[49]["candidate"])

    def test_exclude_straddling_cycles(self):
        self.losses = {20}
        for minute in range(50):
            self.tick(minute)
        self.assertEqual(self.results[49]["reason"], "cycles_complets_insuffisants")

    def test_17_minute_cycles_continuous(self):
        self.losses = set()
        self.cycle_minutes = 17
        for minute in range(52):
            self.tick(minute)
        self.assertEqual([m for m,r in self.results.items() if r["candidate"]], [51])
        self.assertEqual([a["target"] for a in self.actions], [225])

    def test_17_minute_cycles_missing_49(self):
        self.losses = {49}
        self.cycle_minutes = 17
        for minute in range(102):
            self.tick(minute)
        self.assertFalse(self.actions)
        self.assertEqual(min(m for m,r in self.results.items() if r["candidate"]), 68)
        self.assertEqual(self.results[51]["unknown_s"], 180)
        self.assertEqual(self.results[51]["fresh_remaining_s"], 900)
        self.assertEqual(self.results[66]["cycles"], 2)
        self.assertEqual(self.results[68]["cycles"], 3)
        self.assertEqual(self.results[68]["observed_s"], 65*60)
        self.tick(102)
        self.assertEqual([a["target"] for a in self.actions], [225])

    def test_inconclusive_does_not_keep_resetting(self):
        self.losses = {15}
        for minute in range(11):
            self.tick(minute)
        sample = self.ref.samples[-1]
        previous = dict(value=22.5, energy="non_concluant",
                        comparison_ended_at=sample[0], comparison_reason="couverture_energie_insuffisante",
                        context=dict(sample[1][3], outside=sample[2]))
        self.house.data["circuit_c"] = {"day": {"validated": previous}}
        for minute in range(11, 60):
            self.tick(minute)
        self.assertFalse(self.actions)
        self.assertEqual(min(m for m,r in self.results.items() if r["candidate"]), 58)
        self.assertEqual(self.results[58]["previous_energy"], "non_concluant")
        self.assertEqual(self.results[58]["previous_reason"], previous["comparison_reason"])
        self.assertIs(self.house.data["circuit_c"]["day"]["validated"], previous)

    def test_override_found_after_gap_invalidates_reference(self):
        for minute in range(50):
            if minute == 21:
                self.cycles[-1]["room_target_changes"] = 1
            self.tick(minute)
        self.assertIsNone(self.results[49]["candidate"])
        self.assertLess(self.results[49]["observed_s"], 30*60)

    def test_inconclusive_survives_restart_after_confirmed_trial(self):
        self.losses = set()
        self.start_trial()
        self.cycle_context = "mixed"
        for minute in range(47, 226):
            self.tick(minute)
        self.cycle_context = "heating_only"
        self.tick(226)
        self.cycles[-1]["room_target_changes"] = 1
        self.tick(227)
        result = self.house.data["circuit_c"]["day"]["validated"]
        self.assertEqual(result["energy"], "non_concluant")
        self.assertEqual(result["comparison_reason"], "consignes_locales_modifiees")
        self.tick(228)
        self.ref.memory.close()
        self.open_memory()
        restored = self.ref.memory.recall(result["context"], self.last_tick)
        self.assertEqual(restored["energy"], "non_concluant")
        self.assertEqual(restored["comparison_reason"], "consignes_locales_modifiees")
        self.restart()
        self.assertEqual(self.house.data["circuit_c"]["day"]["validated"], result)
        self.assertEqual([a["target"] for a in self.actions], [225])

    def test_incomparable_past_trial_does_not_block_or_supply_evidence(self):
        for minute in range(49):
            if minute == 35:
                self.house.data["circuit_c"] = {"day": {"validated": dict(
                    value=22.5, energy="non_concluant", comparison_ended_at=self.origin + 34*60,
                    context={"outside": -20})}}
            self.tick(minute)
        self.assertNotIn("previous_energy", self.results[48])
        self.assertEqual(self.results[48]["candidate"], 22.5)

    def test_ecs_during_flow_loss_breaks_comparability(self):
        for minute in range(50):
            self.proof["hot_water_pump"] = "on" if minute == 15 else "off"
            self.tick(minute)
        self.assertIsNone(self.results[49]["candidate"])
        self.assertLess(self.results[49]["observed_s"], 35*60)

    def seed_trial(self, verdict, ended, **context_changes):
        sample = self.ref.samples[-1]
        context = dict(sample[1][3], outside=sample[2])
        context.update(context_changes)
        result = dict(previous_value=23, value=22.5, observation_at=ended-5400,
                      comparison_ended_at=ended, context=context, energy=verdict,
                      comparison_reason="couverture_energie_insuffisante" if verdict == "non_concluant" else None)
        self.ref.memory.record(result, self.last_tick)
        return result

    def test_recalls_older_match_after_restart_and_different_trial(self):
        self.tick(0)
        first = self.seed_trial("non_concluant", self.origin-10000)
        self.ref.memory.record(first, self.origin)
        self.seed_trial("defavorable", self.origin-1000, sun="different")
        self.ref.memory.close()
        self.open_memory()
        for minute in range(1, 50):
            self.tick(minute)
        self.assertEqual(self.ref.memory.db.execute("SELECT COUNT(*) FROM trials").fetchone()[0], 2)
        self.assertEqual(self.results[49]["previous_at"], self.origin-10000)
        self.assertEqual(self.results[49]["previous_energy"], "non_concluant")
        self.assertEqual(self.results[49]["cycles"], 2)
        self.assertIsNone(self.results[49]["candidate"])
        self.tick(50)
        self.assertEqual(self.results[50]["cycles"], 3)
        self.assertEqual(self.results[50]["candidate"], 22.5)

    def test_adverse_result_explains_hold_then_expires(self):
        self.tick(0)
        self.seed_trial("defavorable", self.origin-131*60)
        for minute in range(1, 50):
            self.tick(minute)
        self.assertEqual(self.results[48]["retry_remaining_s"], 60)
        self.assertIsNone(self.results[48]["candidate"])
        self.assertEqual(self.results[49]["candidate"], 22.5)

    def test_favorable_history_never_bypasses_missing_flow_or_freshness(self):
        self.losses = {42}
        self.tick(0)
        self.seed_trial("baisse_estimee", self.origin-100)
        for minute in range(1, 51):
            self.tick(minute)
        self.assertEqual(self.results[50]["previous_energy"], "baisse_estimee")
        self.assertTrue(all(r["candidate"] is None for r in self.results.values()))
        self.assertEqual(self.results[50]["fresh_remaining_s"], 540)

    def test_no_future_or_provisional_evidence(self):
        self.tick(0)
        trial = self.seed_trial("provisoire", self.origin-100)
        self.seed_trial("non_concluant", self.origin+100)
        self.seed_trial("gain_non_etabli", self.origin-500)
        self.assertIsNone(self.ref.memory.recall(trial["context"], self.origin-501))
        self.assertEqual(self.ref.memory.recall(trial["context"], self.origin+200)["energy"], "gain_non_etabli")
        self.assertEqual(self.ref.memory.db.execute("SELECT COUNT(*) FROM trials").fetchone()[0], 1)

    def test_different_program_sources_and_hydraulics_are_separate(self):
        self.tick(0)
        trial = self.seed_trial("defavorable", self.origin-100)
        for change in (dict(goals={}), dict(comfort_sources={"salon":"other"}),
                       dict(hydraulic=[]), dict(outside=trial["context"]["outside"]+2.1)):
            self.assertIsNone(self.ref.memory.recall({**trial["context"], **change}, self.origin))

    def test_expired_memory_never_removes_native_comfort_veto(self):
        self.tick(0)
        trial = self.seed_trial("defavorable", self.origin-20000)
        self.house.data["circuit_c"] = {"day": {"failures": [dict(value=22.5,
            reason="confort_degrade", at=self.origin-15000, context=trial["context"])]}}
        for minute in range(1, 50):
            self.tick(minute)
        self.assertIsNone(self.results[49]["candidate"])
        self.assertEqual(self.results[49]["reason"], "palier_refuse_dans_un_contexte_comparable")
        self.assertEqual(self.results[49]["failure_reason"], "confort_degrade")

    def test_confirmed_trial_is_remembered_once_without_claiming_savings(self):
        self.losses = set()
        self.start_trial()
        for minute in range(47, 140):
            self.tick(minute)
        result = self.house.data["circuit_c"]["day"]["validated"]
        self.assertEqual(self.ref.memory.recall(result["context"], self.last_tick)["energy"],
                         "gain_non_etabli")
        self.assertEqual(self.ref.memory.db.execute("SELECT COUNT(*) FROM trials").fetchone()[0], 1)

    def test_two_gaps_count_neither_time_nor_crossing_cycles(self):
        self.losses = {15, 25}
        for minute in range(52):
            self.tick(minute)
        self.assertFalse(self.actions)
        self.assertEqual(self.results[49]["cycles"], 2)
        self.assertEqual(self.results[50]["cycles"], 3)
        self.assertEqual(self.results[50]["observation_remaining_s"], 60)
        self.assertEqual(self.results[51]["unknown_s"], 360)
        self.assertEqual(self.results[51]["observed_s"], 2700)
        self.assertEqual(self.results[51]["candidate"], 22.5)
        self.assertFalse(any(r["candidate"] for m,r in self.results.items() if m < 51))

    def test_freshness_starts_after_last_gap(self):
        self.losses = {15, 42}
        for minute in range(60):
            self.tick(minute)
        self.assertEqual(self.results[58]["fresh_remaining_s"], 60)
        self.assertIsNone(self.results[58]["candidate"])
        self.assertEqual(self.results[59]["candidate"], 22.5)

    def test_third_gap_discards_oldest_segment_only(self):
        self.losses = {15, 25, 35}
        for minute in range(61):
            self.tick(minute)
        self.assertEqual(self.results[60]["unknown_s"], 360)
        self.assertEqual(self.results[60]["observed_s"], 37*60)
        self.assertIsNone(self.results[60]["candidate"])

    def test_late_change_in_first_gap_invalidates_both(self):
        self.losses = {15, 25}
        for minute in range(52):
            if minute == 31:
                self.cycles[1]["wilo_settings_changed"] = True
            self.tick(minute)
        self.assertEqual(self.results[31]["reason"], "changement_pendant_interruption")
        self.assertEqual(self.results[51]["observed_s"], 20*60)
        self.assertIsNone(self.results[51]["candidate"])

    def test_supervised_disarmed_is_not_a_candidate(self):
        self.house.circuit_c_supervised_trial = "disarmed"
        for minute in range(49):
            self.tick(minute)
        self.assertFalse(self.actions)
        self.assertIsNone(self.results[48]["candidate"])
        self.assertEqual(self.results[48]["reason"], "essai_unique_desarme")
        self.assertEqual(self.results[48]["thermal_reason"], "marge_confort")

    def test_expired_permit_is_distinct_from_consumed_even_with_armed_option(self):
        self.house.circuit_c_supervised_trial = "armed"
        self.house.data["supervised_circuit_trial"] = dict(
            state="armed", armed_at=self.origin-86400+30*60, arm_expires_at=self.origin+30*60)
        for minute in range(49):
            self.tick(minute)
        self.assertTrue(self.results[29]["trial_permit_fresh"])
        self.assertFalse(self.results[30]["trial_permit_fresh"])
        self.assertEqual(self.results[48]["trial_state"], "expired")
        self.assertEqual(self.results[48]["trial_mode"], "armed")
        self.assertEqual(self.results[48]["reason"], "autorisation_essai_unique_expiree")
        self.assertIsNone(self.results[48]["candidate"])
        self.assertFalse(self.actions)

    def test_long_gap_after_short_one_restarts_reference(self):
        self.losses = {15, *range(25, 32)}
        for minute in range(52):
            self.tick(minute)
        self.assertEqual(self.results[51]["gaps"], 0)
        self.assertLess(self.results[51]["observed_s"], 20*60)
        self.assertIsNone(self.results[51]["candidate"])
