"""Synthetic observations indexed by minutes from an arbitrary demand edge."""
import copy
import unittest

import boost_observer as b


SAMPLE_ROOM = "zone_a"
BASE_TEMP = 19.0


def frame(minute, *, goal=BASE_TEMP + 1, demand=False, comfort=True, at=None, probe=None):
    observed = minute * 60 if at is None else at
    context = {"zone":SAMPLE_ROOM, "goal":goal, "temp":BASE_TEMP, "demand":demand, "heat":True,
               "supply":52, "outside":4, "gains":"faible", "regime":"day", "source":"thermostat",
               "slot":"slot_a" if comfort else "slot_b"}
    return {"at":observed, "context":context, "continuity":["same_program"],
            "guard":[["same_program"], goal, 100000 if comfort else None],
            "needs_heat":demand and goal-BASE_TEMP>=.45, "comfort":comfort, "slot_start":0 if comfort else None,
            "reports":[observed] if probe is None else [observed, probe]}


class BoostObserverTest(unittest.TestCase):
    def setUp(self):
        self.observer = b.Observer()
        self.data = {}

    def sample(self, minute, **kwargs):
        sample = frame(minute, **kwargs)
        changes, _ = self.observer.observe(self.data, {SAMPLE_ROOM:sample}, minute*60, {SAMPLE_ROOM})
        self.data.update(changes)
        return sample

    def prime(self, **kwargs):
        for minute in range(-10, 0):
            self.sample(minute, **kwargs)

    def test_sustained_demand_on_startup_or_after_gap_is_not_a_new_control(self):
        for minute in list(range(10)) + list(range(30, 45)):
            self.sample(minute, demand=True)
        self.assertFalse(self.data.get("boost_observations"))

    def test_native_program_anchor_and_late_attributed_start_share_the_curve_origin(self):
        self.prime(goal=17, comfort=False)
        onset = self.sample(0, demand=True)
        self.assertEqual(self.data["boost_observations"][SAMPLE_ROOM]["context"]["trigger"], "reprise_programme")
        for minute in range(1, 5):
            current = self.sample(minute, demand=True)
        seed = self.observer.seed_for_order(self.data, SAMPLE_ROOM, current, 240)
        order = {"zone":SAMPLE_ROOM, "boost_observation_seed":seed}
        self.assertIsNotNone(seed)
        self.assertIsNone(self.observer.seed_for_order(self.data, SAMPLE_ROOM, current, 421))
        boost = b.on_confirmation(order, {SAMPLE_ROOM:"receipt"}, 240, 300)["boost_observations"][SAMPLE_ROOM]
        self.assertEqual(boost["start"], onset["at"])
        self.assertEqual(boost["confirmed_at"], 300)
        self.assertEqual(boost["samples"][0], [0,BASE_TEMP])
        self.assertFalse(b.on_confirmation(order, {SAMPLE_ROOM:"receipt"}, 240, 421))
        for minute in range(5, 120):
            self.sample(minute, demand=True)
        self.assertFalse(self.data.get("boost_episodes"))
        self.sample(120, demand=True)
        self.assertEqual(self.data["boost_episodes"][0]["end"], 7200)
        self.assertTrue(self.data["boost_episodes"][0]["complete"])

    def test_missing_source_and_restart_interrupt_but_do_not_create_native_control(self):
        self.prime()
        self.sample(0, demand=True)
        self.assertEqual(self.data["boost_observations"][SAMPLE_ROOM]["context"]["trigger"], "reprise_demande")
        self.observer = b.Observer()
        self.sample(1, demand=True)
        self.assertFalse(self.data["boost_episodes"][0]["complete"])
        for minute in range(2, 20):
            self.sample(minute, demand=True)
        self.assertFalse(self.data["boost_observations"])
        self.sample(20)
        self.sample(21, demand=True)
        updates, closed = self.observer.observe(self.data, {SAMPLE_ROOM:None}, 22*60, ())
        self.assertFalse(closed[0]["complete"])
        self.assertEqual(updates["boost_observations"], {})

    def test_independent_sensor_must_also_report_after_edge(self):
        for minute in range(-10, 0):
            self.sample(minute, probe=minute*60)
        self.sample(0, demand=True, probe=-60)
        self.assertFalse(self.data.get("boost_observations"))
        self.sample(1, demand=True, probe=60)
        self.assertEqual(self.data["boost_observations"][SAMPLE_ROOM]["start"], 60)

    def test_invalid_optional_journal_keeps_owned_command_and_cannot_poison_retention(self):
        journal = {"order":{"eid":SAMPLE_ROOM, "boost_observation_seed":{"kind":"native"}}, "owned":{SAMPLE_ROOM:"receipt"},
                   "boost_episodes":[{}], "boost_observations":{SAMPLE_ROOM:{"kind":"native"}}}
        b.sanitize_journal(journal, {SAMPLE_ROOM})
        self.assertEqual(journal, {"order":{"eid":SAMPLE_ROOM}, "owned":{SAMPLE_ROOM:"receipt"},
                                   "boost_episodes":[], "boost_observations":{}})
        journal["boost_observations"] = None
        b.sanitize_journal(journal, {SAMPLE_ROOM})
        self.assertEqual(journal["boost_observations"], {})

    def test_external_regulator_checked_once_at_onset_and_during_observation(self):
        from unittest.mock import patch
        import test_boost_integration as integration
        rig = integration.BoostIntegrationTest()
        rig.setUp()
        self.addCleanup(rig.doCleanups)
        rig.begin_day(0, enabled=False)
        rooms = (integration.ROOM_A, integration.ROOM_B)
        with patch.object(rig.transport, "clear", return_value=True) as check:
            rig.warm_up(*rooms)
            self.assertEqual(check.call_count, 0)
            for zone in rooms:
                rig.rows[zone]["attributes"]["hvac_action"] = "heating"
            rig.poll(0)
            self.assertEqual(check.call_count, 1)
            self.assertEqual(set(rig.coordinator.data["boost_observations"]), set(rooms))
            check.side_effect = TimeoutError
            rig.poll(1)
            self.assertEqual(check.call_count, 2)
            self.assertFalse(rig.coordinator.data["boost_observations"])
            self.assertTrue(all(not episode["complete"] for episode in rig.coordinator.data["boost_episodes"]))
            check.side_effect = None
            check.return_value = False
            for zone in rooms:
                rig.rows[zone]["attributes"]["hvac_action"] = "idle"
            for minute in range(2, 13):
                rig.poll(minute)
            self.assertEqual(check.call_count, 2)
            for zone in rooms:
                rig.rows[zone]["attributes"]["hvac_action"] = "heating"
            rig.poll(13)
            self.assertEqual(check.call_count, 3)
            self.assertFalse(rig.coordinator.data["boost_observations"])
            self.assertFalse(rig.transport.actions)

    def test_heat_change_before_completion_interrupts_without_claiming_boost(self):
        self.prime()
        sample = self.sample(0, demand=True)
        changed = copy.deepcopy(sample)
        changed["context"]["heat"] = False
        _, closed = self.observer.observe(self.data, {SAMPLE_ROOM:changed}, 60, {SAMPLE_ROOM})
        self.assertEqual(len(closed), 1)
        self.assertFalse(closed[0]["complete"])
