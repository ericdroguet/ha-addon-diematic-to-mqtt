import unittest
from circuit_shadow import Reference
from test_circuit_c import CircuitFixture

class Replay(CircuitFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.ref = Reference()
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
