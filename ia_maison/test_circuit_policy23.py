"""V2.3 comfort policy on synthetic samples and the continuous pilot transport."""
import unittest
from unittest.mock import Mock, patch

import pilot
import policy_v21 as policy
import test_pilot


KITCHEN, LIVING = "climate.cuisine_2", "climate.sejour"
OFFICE, GUEST = "climate.bureau", "climate.chambre_invite"


def snapshot(at, deficits):
    return {e: dict(target=21.5, gap=gap, action="heating" if gap > 0 else "idle",
                    vote=True, reported=at - at % 300) for e, gap in deficits.items()}


def history(deficits, end=900):
    return [(at, None, 2, snapshot(at, deficits), None, 50, 50)
            for at in range(0, end+1, 30)]


def choose(samples, *, gaps=None, zones=None, local=None, current=23., start=0):
    return policy.choose(samples[-1][3], zones or {}, local, current, samples,
                         start, gaps or {}, 0., {})


class Comfort(unittest.TestCase):
    def test_persistence_belongs_to_deficient_room_and_excludes_unknown_time(self):
        samples = history({KITCHEN: .5, LIVING: -.3, OFFICE: -.1}, end=3600)
        rooms = samples[-1][3]
        base, _ = policy.demand_target(rooms)
        self.assertAlmostEqual(choose(samples)["demand_index_c"], base+.4)
        self.assertAlmostEqual(choose(samples, start=1800)["demand_index_c"], base+.2)
        without_gap = samples[:41] + samples[70:]
        self.assertAlmostEqual(choose(without_gap, gaps={2100: 900})["demand_index_c"], base+.3)
        exchanged = snapshot(3600, {KITCHEN: -.3, LIVING: .5, OFFICE: -.1})
        _, score, _, _ = policy.trend(samples, 0, {}, exchanged, 23., 0., {})
        self.assertAlmostEqual(score, base)

    def test_two_real_calls_can_recover_even_with_a_low_index(self):
        samples = history({KITCHEN: .5, LIVING: .4, OFFICE: -.1})
        info = choose(samples)
        self.assertLess(info["demand_index_c"], 23.)
        self.assertEqual(info["proposed_delta"], .5)
        self.assertEqual(info["reason"], "deficit_collectif_confirme")
        self.assertEqual(info["votes"], [KITCHEN, LIVING])
        self.assertIn("15 minutes", policy.explain(samples[-1][3], info, 23.)[0])

    def test_recovery_does_not_count_unknown_time(self):
        samples = history({KITCHEN: .5, LIVING: .4}, end=960)
        del samples[29]
        self.assertEqual(choose(samples[:-2], gaps={900: 60})["trend_remaining_s"], 60)
        self.assertEqual(choose(samples, gaps={900: 60})["reason"], "deficit_collectif_confirme")

    def test_interrupted_call_cannot_use_another_rooms_clock(self):
        samples = history({KITCHEN: .5, LIVING: .4, OFFICE: .3})
        samples[10][3][LIVING]["action"] = "idle"
        samples[18][3][OFFICE]["action"] = "idle"
        self.assertEqual(choose(samples)["trend_remaining_s"], 330)
        samples[-1][3][LIVING]["action"] = "idle"
        self.assertEqual(choose(samples)["trend_remaining_s"], 570)

    def test_recovery_does_not_override_an_active_overheat(self):
        samples = history({KITCHEN: .5, LIVING: .4, GUEST: -.8})
        samples[-1][3][GUEST]["action"] = "heating"
        self.assertEqual(choose(samples)["reason"], "surchauffe_en_demande")
        self.assertEqual(choose(samples)["proposed_delta"], 0)

    def test_only_confirmed_persistent_collective_cold(self):
        for deficits in ({KITCHEN: .5}, {KITCHEN: .5, GUEST: .5}, {KITCHEN: .5, LIVING: .2}):
            with self.subTest(deficits=deficits):
                self.assertEqual(choose(history(deficits))["proposed_delta"], 0)
        samples = history({KITCHEN: .5, LIVING: .4})
        self.assertEqual(choose(samples, zones={KITCHEN: {"slope_30m": .1}})["proposed_delta"], 0)
        samples[0][3][KITCHEN]["gap"] = .6
        self.assertEqual(choose(samples)["proposed_delta"], 0)
        for _, _, _, rooms, *_ in samples:
            rooms[KITCHEN]["reported"] = 0
            rooms[KITCHEN]["gap"] = .5
        info = choose(samples, local={"zone": KITCHEN})
        self.assertEqual(info["reason"], "correction_locale_prioritaire")
        self.assertEqual(info["proposed_delta"], 0)

    def test_anticipation_cannot_create_votes_or_erase_measured_deficits(self):
        samples = history({KITCHEN: -.4, LIVING: -.3})
        for _, _, _, rooms, *_ in samples:
            rooms[KITCHEN]["forecast_gap"] = .5
        info = choose(samples)
        self.assertEqual(info["preheat"], [KITCHEN])
        self.assertEqual(info["proposed_delta"], 0)
        self.assertEqual(choose(samples, current=20.)["proposed_delta"], 0)
        samples = history({KITCHEN: .1, LIVING: -.5})
        for _, _, _, rooms, *_ in samples:
            rooms[KITCHEN]["forecast_gap"] = 0.
        self.assertEqual(choose(samples)["proposed_delta"], 0)

    def test_preheat_supports_two_real_calls_but_not_one(self):
        samples = history({KITCHEN: .4, LIVING: .2, OFFICE: -.5})
        self.assertEqual(choose(samples)["proposed_delta"], 0)
        for _, _, _, rooms, *_ in samples:
            rooms[OFFICE]["forecast_gap"] = 2.
        info = choose(samples)
        self.assertEqual(info["votes"], [KITCHEN, LIVING])
        self.assertEqual(info["reason"], "deficit_collectif_confirme")
        samples[-1][3][LIVING]["action"] = "idle"
        self.assertEqual(choose(samples)["proposed_delta"], 0)


class PilotRecovery(unittest.TestCase):
    def test_flat_collective_cold_single_step_then_verify_before_any_other_order(self):
        x = test_pilot.Range("test_down_and_restart")
        self.addCleanup(x.doCleanups)
        with patch.object(pilot, "ContinuousPilot", pilot.AdaptivePilot):
            x.setUp()
        x.backend.write = Mock()
        for eid in (KITCHEN, LIVING):
            x.rows[eid]["attributes"].update(current_temperature=21.1, hvac_action="heating")
        for m in range(15):
            x.tick(m)
            self.assertEqual(x.actions, [])
        x.tick(15)
        self.assertEqual([a["target"] for a in x.actions], [235])
        x.apply_command()
        for m in range(16, 36):
            x.tick(m)
            self.assertEqual(x.house.data["phase"], "active")
        self.assertEqual(len(x.actions), 1)
        x.backend.write.assert_not_called()
