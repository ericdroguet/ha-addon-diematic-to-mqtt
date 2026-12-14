"""Source provenance and per-channel evidence for a synthetic circuit trial."""
import unittest

import circuit_c as c


ZONE = "climate.room_a"
PROBE = "sensor.room_a_air"
OTHER = "climate.room_b"
START = 10000
CONFIG = c.Settings(schedule="schedule.test")
GOALS = {ZONE: 20., OTHER: 20.}


def water(stamp, shift=0.):
    return {"stamp": stamp, "outside": 6., "regime": "day", "sun": "low",
            "pump_settings": (1,), "signature": ("schedule",), "circuit_limit": 70.,
            "boiler_limit": 75., "boiler_target": 55., "boiler_temp": 54.,
            "target": 45.+shift, "supply": 45.+shift}


def rooms(stamp, *, gap=-.10, probe=PROBE, head_at=None, probe_at=None):
    head_at = stamp if head_at is None else head_at
    probe_at = stamp if probe_at is None else probe_at
    zone = {"target": GOALS[ZONE], "gap": gap, "vote": True,
            "reported": probe_at, "reports": {ZONE: head_at, PROBE: probe_at},
            "thermal_gaps": {ZONE: gap, PROBE: gap}}
    if probe:
        zone.update(comfort_source=probe, reports={ZONE: head_at, probe: probe_at},
                    thermal_gaps={probe: gap})
    other = {"target": GOALS[OTHER], "gap": 0., "vote": True, "reported": stamp,
             "reports": {OTHER: stamp}, "thermal_gaps": {OTHER: 0.}}
    return {ZONE: zone, OTHER: other}


def context(sample):
    return c.context(water(START), GOALS, CONFIG, rooms=sample)


def trial(*, rise=False, confirmation=None, dispatched=None):
    dispatched = rooms(START-10) if dispatched is None else dispatched
    confirmation = rooms(START) if confirmation is None else confirmation
    order = {"want": 23.5 if rise else 22.5, "before": 23., "fallback": 23.,
             "context": context(dispatched), "goals": GOALS, "gaps": {OTHER: .4},
             "votes": [OTHER], "outside_before": 6., "stable_at_target": not rise}
    return c.Trial(START, order, water(START), confirmation, [], command_at=START-10)


def tick(active, minute, sample, *, deadline=False):
    now = START + 60*minute
    shift = 1. if active.order["want"] > active.order["before"] else -1.
    return active.observe(now, water(now, shift), sample, [], 120, at_deadline=deadline)


class AmbientTrialTest(unittest.TestCase):
    def test_historical_contexts_remain_compatible_only_with_same_source(self):
        original = c.context(water(START), GOALS, CONFIG)
        historical = context(rooms(START, probe=None))
        external = context(rooms(START))
        replacement = context(rooms(START, probe="sensor.replacement"))
        self.assertEqual(original, historical)
        self.assertTrue(c.comparable(original, historical))
        self.assertTrue(c.comparable(external, context(rooms(START+1))))
        for a, b in ((historical, external), (external, historical), (replacement, external)):
            with self.subTest(a=a, b=b):
                self.assertFalse(c.comparable(a, b))

    def test_previous_secondary_reports_do_not_qualify_new_primary(self):
        secondary = rooms(START-60, probe=None)
        current = rooms(START)
        self.assertFalse(c.independent_room_reports(current, [secondary], START))
        self.assertFalse(c.stable_at_target(current, [secondary], START))
        self.assertTrue(c.stable_at_target(current, [rooms(START-60)], START))

    def test_loss_at_confirmation_cannot_be_repaired_inside_same_trial(self):
        for rise in (False, True):
            with self.subTest(rise=rise):
                active = trial(rise=rise, confirmation=rooms(START, probe=None))
                self.assertEqual(tick(active, 1, rooms(START+60)), ("mesure_confort_non_confirmee", None))

    def test_other_zones_call_for_heat_does_not_mask_external_loss(self):
        now = START+60
        absent = rooms(now)
        del absent[ZONE]
        no_vote = rooms(now)
        no_vote[ZONE]["vote"] = False
        head_removed = rooms(now)
        del head_removed[ZONE]["reports"][ZONE]
        both_thermal = rooms(now)
        both_thermal[ZONE]["thermal_gaps"][ZONE] = -.6
        for sample in (absent, no_vote, head_removed, both_thermal, rooms(now, probe="sensor.replaced")):
            with self.subTest(sample=sample):
                self.assertEqual(tick(trial(rise=True), 1, sample), ("mesure_confort_non_confirmee", None))

    def test_either_clock_frozen_while_the_other_advances(self):
        for sensor in ("probe_at", "head_at"):
            with self.subTest(sensor=sensor):
                active = trial()
                for minute in range(1, 17):
                    result = tick(active, minute, rooms(START+60*minute, **{sensor: START}))
                    if minute <= 15:
                        self.assertEqual(result, (None, None))
                self.assertEqual(result, ("mesure_confort_non_confirmee", None))

    def test_future_reordered_or_conflicting_sample_is_inconclusive(self):
        now = START+60
        for sample in (rooms(now, head_at=now+1), rooms(now, probe_at=START-1),
                       rooms(now, probe_at=START, gap=.4)):
            with self.subTest(sample=sample):
                self.assertEqual(tick(trial(), 1, sample), ("mesure_confort_non_confirmee", None))

    def test_cold_before_confirmation_and_next_fresh_hot_report(self):
        # A delayed state may contain a real report from either side of dispatch.
        for reported in (START-15, START-5):
            with self.subTest(reported=reported):
                active = trial(confirmation=rooms(START, gap=.35, probe_at=reported))
                self.assertEqual(tick(active, 1, rooms(START+60)), ("deficit_present_avant_confirmation", None))

    def test_cold_ambient_after_confirmation_rejects_current_step(self):
        self.assertEqual(tick(trial(), 1, rooms(START+60, gap=.31)), ("confort_degrade", None))

    def test_partial_cooling_requires_ten_minutes_of_new_ambient_reports(self):
        active = trial()
        for minute in range(1, 12):
            result = tick(active, minute, rooms(START+60*minute, gap=.20))
            if minute <= 10:
                self.assertEqual(result, (None, None))
        self.assertEqual(result, ("confort_degrade", None))

    def test_constant_ambient_with_new_reports_allows_provisional_step(self):
        active = trial()
        for minute in range(1, 91):
            result = tick(active, minute, rooms(START+60*minute), deadline=minute == 90)
            if minute < 90:
                self.assertEqual(result, (None, None))
        why, stored = result
        self.assertEqual(why, "palier_valide")
        self.assertEqual((stored["value"], stored["context"]["comfort_sources"]), (22.5, {ZONE: PROBE}))
        self.assertEqual((stored["energy"], stored["energy_reference"]), ("provisoire", []))

    def test_higher_step_for_other_room_needs_two_recent_reports_from_both_channels(self):
        for sensor in ("probe_at", "head_at"):
            with self.subTest(sensor=sensor):
                active = trial(rise=True)
                for minute in range(1, 91):
                    # At minute 90 only the minute-76 stamp is still in the last 15 minutes.
                    stamp = START+60*min(minute, 74) if minute < 76 else START+60*76
                    result = tick(active, minute, rooms(START+60*minute, **{sensor: stamp}),
                                  deadline=minute == 90)
                    if minute < 90:
                        self.assertEqual(result, (None, None))
                self.assertEqual(result, ("confort_non_confirme_fin_essai", None))

    def test_default_reduction_still_sees_the_local_thermostat_temperature(self):
        active = trial(dispatched=rooms(START-10, probe=None), confirmation=rooms(START, probe=None))
        sample = rooms(START+60, probe=None, gap=.4)
        sample[ZONE]["thermal_gaps"][PROBE] = -.1
        self.assertEqual(tick(active, 1, sample), ("confort_degrade", None))
