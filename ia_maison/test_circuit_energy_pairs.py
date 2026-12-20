"""Offline matched-cycle comparisons using the actual hydraulic cycle producer."""
import json
import unittest

import circuit_c
import circuit_energy_pairs as pairs
import house_control as h
import hydraulic
from test_circuit_c import CircuitFixture
from test_wilo_observation import points


ROOM = "climate.lab_native"
AMBIENT = "climate.lab_ambient"
GOALS = {ROOM:21.5, AMBIENT:21.5}
CONTEXT = {"sun":"faible", "hydraulic":[4,64.5], "goals":GOALS,
           "comfort_sources":{AMBIENT:"sensor.lab_temperature"}}


def cycle(start, *, goals=GOALS, outside=4.5, elevation=20., cloud=90., rate=1.2,
          setting=64.5, native_gap=.1, head_gap=.1, native_slope=0., action="idle"):
    initial = {room:[native_gap,native_slope] for room in goals}
    if AMBIENT in goals:
        initial[AMBIENT] = [head_gap,0.]
    samples = points(start,setting)
    for t, sample in samples:
        sample.update(outdoor=outside, sun_elevation=elevation, cloud_coverage=cloud,
                      fuel_l=10+rate*(t-start)/3600, rooms_expected=len(goals),
                      rooms={room:{"target":goal,"temp":goal-initial[room][0],"action":action}
                             for room,goal in goals.items()})
    return hydraulic.summarize_cycle(samples,initial)


def comparison(before, after, ctx=CONTEXT):
    reference = json.loads(json.dumps(pairs.pack_reference(before)))
    metrics = circuit_c.comparison_metrics(circuit_c.metrics(before),reference,after,ctx)
    return metrics, circuit_c.energy_verdict(*metrics)


class EnergyPairsTest(unittest.TestCase):
    def test_only_boiler_dhw_matters_to_circuit_c(self):
        for state in ("unknown", "active", "off", None):
            c = cycle(1000)
            if state is None:
                c.pop("electric_ecs_context")
            else:
                c["electric_ecs_context"] = state
            self.assertEqual(circuit_c.compared_cycles([c], 0, 2000, 4.5), [c])
            self.assertEqual(len(pairs.pack_reference([c])), 1)
            for primary in ("ecs_active", "mixed", "unknown"):
                blocked = dict(c, context=primary)
                self.assertEqual(circuit_c.compared_cycles([blocked], 0, 2000, 4.5), [])
                self.assertEqual(pairs.pack_reference([blocked]), [])

    def test_disjoint_complete_cycles_from_producer_and_no_fuel_based_matching(self):
        before = [cycle(i*200) for i in range(3)]
        unsuitable = [cycle(1000+i*200, cloud=10., rate=4.) for i in range(3)]
        after = [cycle(2000+i*200, cloud=83., rate=1.1) for i in range(3)]
        (lhs,rhs), verdict = comparison(before, unsuitable+after)
        self.assertEqual((lhs["cycles"],rhs["cycles"],lhs["fioul_estime_l_h"],rhs["fioul_estime_l_h"]),
                         (3,3,1.2,1.1))
        self.assertEqual(verdict,"baisse_estimee")
        (lhs,rhs), verdict = comparison(before,unsuitable+after[:2]*3)
        self.assertEqual((lhs["cycles"],rhs["cycles"],verdict),(2,2,"provisoire"))
        self.assertEqual(comparison(before,unsuitable,{"sun":"faible"})[1],"defavorable")

    def test_weak_daylight_alone_never_makes_a_comparison(self):
        before = [cycle(i*200) for i in range(3)]
        for changes in ({"cloud":74.}, {"cloud":None}, {"elevation":26.}, {"elevation":-2.},
                        {"outside":6.6}, {"action":"heating"}, {"native_gap":.5},
                        {"native_slope":.6}, {"setting":60.}, {"goals":{ROOM:21.5}}):
            with self.subTest(changes=changes):
                after = [cycle(1000+i*200,rate=2.5,**changes) for i in range(3)]
                (lhs,rhs), verdict = comparison(before,after)
                self.assertEqual((lhs["cycles"],rhs["cycles"],verdict),(0,0,"provisoire"))
        after = [cycle(1000+i*200,elevation=25.,cloud=75.,head_gap=3.) for i in range(3)]
        self.assertEqual(comparison(before,after)[1],"gain_non_etabli")

    def test_missing_reset_or_inadequate_coverage_does_not_make_failure(self):
        before = [cycle(i*200) for i in range(3)]
        after = [cycle(1000+i*200, rate=5.) for i in range(3)]
        for change in ({"fuel_coverage":.89}, {"fuel_counter_discontinuities":1},
                       {"wilo_observation":None}, {"mean_coverage_seconds":{"outdoor":161}}):
            broken = [*after[:2],{**after[2],**change}]
            self.assertEqual(comparison(before,broken)[1],"provisoire")
        for reference in (None, {}, [{"observed":{}}]):
            self.assertEqual(circuit_c.comparison_metrics(circuit_c.metrics(before),reference,
                                                         after,CONTEXT)[0]["cycles"],0)

    def test_alternative_matching_recovers_three_distinct_pairs(self):
        before = [cycle(i*200,outside=outdoor) for i,outdoor in enumerate((4.,3.,7.))]
        after = [cycle(1000+i*200,outside=outdoor) for i,outdoor in enumerate((4.,6.,7.))]
        (lhs,rhs), verdict = comparison(before,after)
        self.assertEqual((lhs["cycles"],rhs["cycles"],verdict),(3,3,"gain_non_etabli"))

    def test_night_does_not_require_daytime_cloud_estimate(self):
        before = [cycle(i*200,elevation=-5.,cloud=None) for i in range(3)]
        after = [cycle(1000+i*200,elevation=-15.,cloud=None) for i in range(3)]
        self.assertEqual(comparison(before,after,{**CONTEXT,"sun":"nuit"})[1],"gain_non_etabli")
        self.assertEqual(comparison(before,after)[1],"provisoire")


class EnergyPairsCoordinatorTest(CircuitFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.rows[h.SALON_PROBE]["attributes"].update(device_class="temperature", unit_of_measurement="°C")
        self.restart(circuit_c_ambient_sources={h.SALON:h.SALON_PROBE})
        self.cloud = 90.
        self.rate = 1.2
        self.goals = {eid:self.rows[eid]["attributes"]["temperature"] for eid in h.DANFOSS}
        # Ingest summaries at the same boundary used by the add-on. The
        # fixture's burner events define timestamps; the sampler supplies context.
        owner = self
        class Cycles(list):
            def append(self, event):
                summary = cycle(event["next_start"]-180,goals=owner.goals,cloud=owner.cloud,rate=owner.rate)
                super().append(summary)
        self.cycles = Cycles()

    def start_ambient_trial(self):
        for minute in range(52):
            self.tick(minute)
        self.assertEqual(self.house.data["phase"],"pending")
        self.apply_command()
        self.tick(52)
        self.assertEqual(self.house.data["phase"],"active")

    def test_different_clouds_cannot_reject_trial_then_late_three_gray_pairs_can(self):
        self.start_ambient_trial()
        self.cloud, self.rate = 15., 2.
        for minute in range(53,236):
            self.tick(minute)
        record = self.house.data["circuit_c"]["day"]
        self.assertEqual((record["validated"]["energy"],record["failures"]),("provisoire",[]))
        self.assertTrue(record["validated"]["energy_reference"])
        self.assertNotIn("energy_reference", self.house.reply()["session"]["circuit_c"]["day"]["validated"])
        self.assertEqual([command["target"] for command in self.actions],[225])
        self.cloud = 87.
        for minute in range(236,262):
            self.tick(minute)
        result = self.house.data["circuit_c"]["day"]["validated"]
        self.assertEqual((result["cycles_avant"]["cycles"],result["cycles_apres"]["cycles"],result["energy"]),
                         (3,3,"defavorable"))
        self.assertNotIn("energy_reference",result)
        self.assertEqual([command["target"] for command in self.actions],[225,230])

    def test_unmatched_record_expires_without_retry_ban_or_new_unmeasured_descent(self):
        self.start_ambient_trial()
        self.cloud, self.rate = None, 2.
        for minute in range(53,465):
            self.tick(minute)
        record = self.house.data["circuit_c"]["day"]
        self.assertEqual(record["validated"]["energy"],"non_concluant")
        self.assertEqual(record["validated"]["comparison_reason"],"couverture_energie_insuffisante")
        self.assertEqual(record["failures"],[])
        self.assertNotIn("energy_reference",record["validated"])
        self.assertEqual([cmd["target"] for cmd in self.actions],[225])
