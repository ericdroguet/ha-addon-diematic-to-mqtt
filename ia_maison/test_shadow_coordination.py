import unittest

import house_control as h
from shadow_autonomy import AutonomousReplay
from test_circuit_c import CircuitFixture, SCHEDULE, cold, iso, put_flow_proof


class CoordinationTest(CircuitFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.house = AutonomousReplay(self.path.parent, SCHEDULE)
        self.house.activate(self.origin)
        self.actions = self.house.backend.commands
        self.zones = [e for e in h.DANFOSS if e != h.SALON][:3]
        self.zone = self.zones[0]
        self.flow = 2.4

    def deliver_flow(self, acquired_at, **kwargs):
        if self.flow is None:
            self.rows.pop(h.FLOW_PROOF, None)
            return
        self.rows[h.FLOW]["state"] = str(self.flow)
        put_flow_proof(self.rows, acquired_at, 1+int(acquired_at-self.origin), value=self.flow)

    def poll(self, minute):
        count = len(self.actions)
        self.tick(minute)
        self.assertIsNone(self.house.error)
        self.assertLessEqual(len(self.actions)-count, 1)
        return self.house.explanation["coordination"]

    def confirm(self, minute):
        command = self.actions[-1]
        room = self.rows[command["eid"]]
        room["attributes"]["temperature"] = command["target"]
        room.update(last_updated=iso(self.origin+minute*60), context={"id":command["id"]})
        self.poll(minute)

    def start_local(self):
        cold(self.rows, self.zone)
        self.poll(0)
        self.assertFalse(self.actions)
        decision = self.poll(1)
        self.assertEqual(decision["lever"], "danfoss")
        self.assertEqual((self.actions[0]["eid"], self.actions[0]["target"]), (self.zone, 22.))
        self.assertEqual(self.house.data["phase"], "pending")
        self.confirm(2)
        self.assertEqual(self.house.data["phase"], "active")

    def test_one_local_step_then_owned_return_no_parallel_action(self):
        self.start_local()
        cold(self.rows, self.zones[1])
        self.assertEqual(self.poll(3)["lever"], "follow_up")
        self.assertEqual(len(self.actions), 1)
        self.rows[self.zone]["attributes"]["current_temperature"] = 21.5
        self.poll(4)
        self.assertEqual(self.actions[1]["target"], 21.5)
        self.confirm(5)
        self.assertEqual(self.house.data["phase"], "idle")
        self.assertEqual([a["eid"] for a in self.actions], [self.zone, self.zone])

    def test_manual_override_is_never_overwritten(self):
        self.start_local()
        self.rows[h.DANFOSS[self.zone]]["state"] = "manual"
        self.rows[self.zone]["attributes"]["temperature"] = 20.
        self.poll(3)
        self.assertEqual(len(self.actions), 1)
        self.assertEqual(self.house.data["phase"], "attention")

    def test_deactivation_preserves_local_return(self):
        self.start_local()
        self.house.deactivate(self.last_tick)
        self.poll(3)
        self.assertEqual(self.actions[-1]["target"], 21.5)
        self.confirm(4)
        self.assertFalse(self.house.enabled)

    def test_missing_readback_quarantines_even_after_restart(self):
        cold(self.rows, self.zone)
        for minute in range(7):
            self.poll(minute)
        self.assertEqual(len(self.actions), 1)
        self.assertEqual(self.house.data["phase"], "idle")
        self.assertIn(self.zone, self.house.unresolved_incidents())
        self.house = AutonomousReplay(self.path.parent, SCHEDULE)
        self.actions = self.house.backend.commands
        self.assertIn(self.zone, self.house.unresolved_incidents())
        for minute in range(7, 12):
            self.poll(minute)
        self.assertFalse(self.actions)

    def test_missing_flow_does_not_authorize_local_override(self):
        cold(self.rows, self.zone)
        self.flow = None
        for minute in range(3):
            self.assertEqual(self.poll(minute)["reason"], "preuve_hydraulique_incomplete")
        self.assertFalse(self.actions)

    def test_low_flow_with_broad_demand_investigates_without_writing(self):
        for eid in self.zones:
            cold(self.rows, eid)
        self.flow = .9
        self.assertEqual(self.poll(0)["lever"], "hold")
        self.assertEqual(self.poll(1)["lever"], "hold")
        self.assertEqual(self.poll(2)["lever"], "diagnostic_wilo")
        self.assertFalse(self.actions)
        self.flow = 2.4
        self.assertEqual(self.poll(3)["low_samples"], 0)
        self.assertFalse(self.actions)

    def test_ecs_preempts_demand_and_breaks_flow_series(self):
        self.flow = .1
        cold(self.rows, self.zone)
        self.poll(0)
        self.poll(1)
        self.proof["hot_water_pump"] = "on"
        self.assertEqual(self.poll(2)["low_samples"], 0)
        self.proof["hot_water_pump"] = "off"
        self.assertEqual(self.poll(3)["lever"], "hold")
        self.assertFalse(self.actions)

    def test_cool_supply_does_not_force_unapproved_raise(self):
        self.proof.update(zone_c_target_temp=39., zone_c_departure_temp=39.)
        for eid in self.zones:
            cold(self.rows, eid)
        for minute in range(48):
            decision = self.poll(minute)
        self.assertEqual(decision["lever"], "diagnostic_c")
        self.assertFalse(self.actions)

    def test_comfortable_rooms_leave_circuit_trial_available(self):
        for minute in range(52):
            decision = self.poll(minute)
        self.assertEqual(decision["lever"], "circuit_c")
        self.assertEqual([a["target"] for a in self.actions], [225])

    def test_multiple_demands_select_only_one_head(self):
        for i, eid in enumerate(self.zones):
            cold(self.rows, eid, 20.4-i*.2)
        self.poll(0)
        self.poll(1)
        self.assertEqual([a["eid"] for a in self.actions], [self.zones[-1]])

    def test_local_trial_stops_at_deadline_without_progress(self):
        self.start_local()
        for minute in range(3, 22):
            self.poll(minute)
            if len(self.actions)>1:
                break
        self.assertEqual([a["target"] for a in self.actions], [22.,21.5])
        self.confirm(minute+1)
        self.assertEqual(self.house.data["phase"], "idle")

    def test_final_read_cannot_start_local_boost_without_proof(self):
        cold(self.rows, self.zone)
        self.poll(0)
        original = self.house.step
        def step(rows, clean, now, **kwargs):
            return original(rows, clean, now, reread=lambda: {
                k:v for k,v in rows.items() if k != h.FLOW_PROOF}, **kwargs)
        self.house.step = step
        self.poll(1)
        self.assertFalse(self.actions)

    def test_duplicate_flow_packets_are_not_independent(self):
        self.flow = .1
        cold(self.rows, self.zone)
        self.poll(0)
        self.deliver_flow = lambda *a, **k: None
        self.poll(1)
        self.assertEqual(self.poll(2)["low_samples"], 1)
        self.assertEqual(self.poll(3)["low_samples"], 0)
        self.assertFalse(self.actions)

    def test_trace_distinguishes_proposal_from_confirmed_return(self):
        self.start_local()
        self.rows[self.zone]["attributes"]["current_temperature"] = 21.5
        self.poll(3)
        self.confirm(4)
        history = self.house.data["offline_decisions"]
        self.assertEqual([d["sent_target_c"] for d in history if d["sent"]], [22., 21.5])
        self.assertEqual(history[-1]["phase"], "idle")
        self.assertFalse(history[-1]["sent"])
        self.assertEqual(AutonomousReplay(self.path.parent, SCHEDULE).data["offline_decisions"], history)
