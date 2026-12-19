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
                self.results[minute] = self.ref.compare(self.house, rows, before, now)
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
