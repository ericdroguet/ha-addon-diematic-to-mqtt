"""Generated response curves for two invented zones on an arbitrary relative clock."""
import copy
import unittest

import boost_learning as learning


DAY = 86400
CURRENT = 100 * DAY
BASE_TEMP = 19.0
GOAL = BASE_TEMP + 1.0
CONTEXT = {"zone":"zone_a", "goal":GOAL, "slot":"slot_a", "temp":BASE_TEMP, "slope":0.,
           "heat":True, "supply":47., "gains":"faibles", "source":"thermostat",
           "demand":True, "outside":5., "trigger":"reprise_demande", "regime":"jour"}


def natural(m):
    return min(GOAL, BASE_TEMP + .014*m)


def fast(m):
    return min(GOAL, BASE_TEMP + .05*m)


def overshoot(m):
    return fast(m) + max(0., .7 - abs(m-70)*.04)


def flat(m):
    return BASE_TEMP


def partial(m):
    return min(BASE_TEMP + .62, BASE_TEMP + .02*m)


def episode(day, kind, curve=natural, dose=20, context=None, *, phase=None, extra=0):
    start = DAY * day
    phase = (dose if kind == "boost" else 30) if phase is None else phase
    last = phase + 90 + extra
    minutes = sorted({*range(0, last+1, 5), phase, last})
    return {"start":start, "returned_at":start+phase*60, "end":start+last*60, "kind":kind,
            "context":dict(CONTEXT if context is None else context), "complete":True,
            "confirmed":kind == "boost", "planned_minutes":dose,
            "samples":[[start+t*60, curve(t)] for t in minutes]}


def observations(native_curve, boost_curve, **kwargs):
    return [episode(d,"native",native_curve,**kwargs) for d in (1,2)] + [
        episode(d,"boost",boost_curve,**kwargs) for d in (4,5)]


class BoostLearningTest(unittest.TestCase):
    def test_outcomes_measure_durable_achievement_deficit_and_late_overshoot(self):
        for control, treated, expected in (
            (natural, fast, "utile"),
            (natural, natural, "sans_benefice_mesurable"),
            (flat, partial, "rechauffement_insuffisant"),
            (natural, overshoot, "depassement_observe"),
        ):
            with self.subTest(expected=expected):
                native = episode(1, "native", control)
                boost = episode(4, "boost", treated)
                result = learning.assess(boost, [native], CURRENT)
                self.assertEqual(result["result"], expected)
                if expected == "utile":
                    self.assertLess(result["boost"]["minutes_to_band"],result["native"]["minutes_to_band"])
                    self.assertLess(result["boost"]["deficit_degree_hours"],result["native"]["deficit_degree_hours"])
                if expected == "depassement_observe":
                    self.assertGreater(result["boost"]["post_overshoot"], .6)
                    self.assertGreater(result["boost"]["at_30"], GOAL - .2)

    def test_same_late_peak_without_boost_is_not_counted_as_an_extra_overshoot(self):
        episodes = observations(overshoot, overshoot)
        self.assertEqual(learning.recommend(CONTEXT, episodes, CURRENT)["action"], "avoid")
        for result in learning.recommend(CONTEXT, episodes, CURRENT)["evidence"]:
            self.assertEqual(result["result"], "sans_benefice_mesurable")

    def test_short_lived_touch_of_the_band_does_not_count_as_sustained(self):
        def transient(m):
            return GOAL if m in (30,35) else BASE_TEMP
        outcome = learning.assess(episode(4,"boost",transient), [episode(1,"native",flat)], CURRENT)
        self.assertIsNone(outcome["boost"]["minutes_to_band"])
        self.assertEqual(outcome["result"], "rechauffement_insuffisant")

    def test_matched_end_is_anchored_to_the_real_return(self):
        native = episode(1,"native",natural,phase=30)
        boost = episode(4,"boost",natural,dose=18,phase=22)
        outcome = learning.assess(boost, [native], CURRENT)
        for arm in ("native","boost"):
            self.assertAlmostEqual(outcome[arm]["at_return"], natural(22))
            self.assertAlmostEqual(outcome[arm]["at_30"], natural(52))
            self.assertAlmostEqual(outcome[arm]["at_90"], natural(112))
        short = episode(1,"native",natural,phase=18)
        self.assertEqual(learning.assess(boost,[short], CURRENT)["result"], "non_concluant")

    def test_only_completed_observations_available_at_decision_time_are_used(self):
        episodes = observations(natural,overshoot)
        boost = episodes[-1]
        self.assertEqual(learning.assess(boost,episodes,boost["end"]-1)["result"], "non_concluant")
        self.assertEqual(learning.recommend(CONTEXT,episodes,boost["end"]-1)["pairs"],1)
        prior = episodes[0]
        closer_but_later = episode(6,"native",fast)
        self.assertEqual(learning.assess(boost,[prior,closer_but_later],CURRENT)["native_start"],prior["start"])
        self.assertEqual(learning.assess(boost,[closer_but_later],boost["end"])["result"],"non_concluant")

    def test_same_native_or_overlapping_replays_are_only_one_vote(self):
        episodes = observations(natural,overshoot)
        for history in ([episodes[0],episodes[0],*episodes[2:]],
                        [*episodes[:2],episodes[2],copy.deepcopy(episodes[2])]):
            with self.subTest():
                policy = learning.recommend(CONTEXT,history,CURRENT)
                self.assertEqual((policy["action"],policy["pairs"]),("normal",1))

    def test_schedule_source_context_and_initial_conditions_restrict_comparisons(self):
        episodes = observations(natural,overshoot)
        for key, value in (("zone","zone_b"),("goal", GOAL + .5),("slot","slot_b"),("temp", BASE_TEMP + .5),
                           ("slope",.3),("source","autre"),("heat",False),("demand",False),
                           ("supply",40.),("outside",8.),("gains","inconnu"),
                           ("trigger","reprise_programme"),("regime","nuit")):
            with self.subTest(key=key):
                context = {**CONTEXT,key:value}
                self.assertEqual(learning.recommend(context,episodes,CURRENT)["pairs"],0)

    def test_interruption_unconfirmed_command_missing_or_stale_reports_cannot_vote(self):
        base = observations(natural,overshoot)
        for key, value in (("confirmed",False),("complete",False),
                           ("confirmed_at","inconnu"),("sent_at",base[-1]["returned_at"]+60),
                           ("samples",base[-1]["samples"][:-4]),
                           ("samples",base[-1]["samples"][:2]+base[-1]["samples"][5:]),
                           ("samples",base[-1]["samples"][:1]*25)):
            with self.subTest(key=key):
                changed = {**base[-1], key:value}
                self.assertEqual(learning.assess(changed,base[:2],CURRENT)["result"],"non_concluant")
                self.assertEqual(learning.recommend(CONTEXT,base[:-1]+[changed],CURRENT)["pairs"],1)

    def test_shorten_then_hold_until_two_deficient_responses_at_the_new_dose(self):
        history = [episode(day,"native",flat) for day in (1,2,3,4)]
        history += [episode(day,"boost",overshoot) for day in (5,6)]
        self.assertEqual(learning.recommend(CONTEXT,history,CURRENT)["minutes"],18)
        history.append(episode(7,"boost",partial,18))
        held = learning.recommend(CONTEXT,history,CURRENT)
        self.assertEqual((held["action"],held["minutes"],held["previous_minutes"]),("normal",18,18))
        history.append(episode(8,"boost",partial,18))
        raised = learning.recommend(CONTEXT,history,CURRENT)
        self.assertEqual((raised["action"],raised["minutes"],raised["previous_minutes"]),("lengthen",20,18))
        self.assertEqual(len({e["native_start"] for e in raised["evidence"]}),2)

    def test_partial_local_warming_can_support_only_a_bounded_duration_increase(self):
        for dose, maximum, expected in ((16,20,18),(18,19,19),(20,20,20),(16,16,16)):
            with self.subTest(dose=dose,maximum=maximum):
                policy = learning.recommend(CONTEXT,observations(flat,partial,dose=dose),CURRENT,
                                            max_minutes=maximum)
                self.assertEqual(policy["minutes"],expected)
                self.assertEqual(policy["action"],"lengthen" if expected > dose else "normal")

    def test_hot_supply_alone_no_local_heat_no_demand_or_short_exposure_cannot_extend(self):
        for context, curve in ((CONTEXT,flat),({**CONTEXT,"local_heat":False},partial),
                               ({**CONTEXT,"demand":False},partial),({**CONTEXT,"heat":False},partial)):
            with self.subTest(context=context, curve=curve.__name__):
                policy = learning.recommend(context,observations(flat,curve,dose=16,context=context),CURRENT)
                self.assertEqual((policy["action"],policy["minutes"]),("normal",16))
        early = observations(flat,partial,dose=16)
        for boost in early[2:]:
            boost["confirmed_at"] = boost["start"]+6*60
        self.assertEqual(learning.recommend(CONTEXT,early,CURRENT)["minutes"],16)

    def test_late_native_rise_prevents_increasing_duration(self):
        def late(m):
            return BASE_TEMP + max(0.,min(.55,(m-45)*.014))
        episodes = observations(late,partial,dose=16)
        self.assertNotEqual(learning.recommend(CONTEXT,episodes,CURRENT)["action"],"lengthen")

    def test_a_single_recent_confirmed_lower_dose_is_never_raised_implicitly(self):
        history = [episode(1,"native",flat),episode(5,"boost",partial,16)]
        self.assertEqual(learning.recommend(CONTEXT,history,CURRENT)["minutes"],16)

    def test_repeatable_no_benefit_avoids_only_the_matching_context(self):
        episodes = observations(natural,natural)
        self.assertEqual(learning.recommend(CONTEXT,episodes,CURRENT)["action"],"avoid")
        self.assertEqual(learning.recommend({**CONTEXT,"zone":"zone_b"},episodes,CURRENT)["action"],"normal")


if __name__ == "__main__":
    unittest.main()
