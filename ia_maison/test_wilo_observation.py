import copy
import unittest

import hydraulic
import wilo_observation as wilo

INITIAL={"climate.synthetic":[.5,.1]}

def points(start,setting):
    samples=[]
    for i,burner in enumerate((1,1,0,1)):
        samples.append((start+i*60,{
            "burner":burner,"boiler":60+i,"stage1":burner,"stage2":0,
            "kw":24.,"flow":2.4,"supply":55.,"return":46.,"delta":9.,
            "valve_command":"idle","rpm":1750.,"head_m":2.5,"electric_pump_w":35.,
            "mix_proxy":.4,"outdoor":5.,"target_departure":55.,
            "pump":1,"ecs":0,"electric":0,"electric_w":0.,
            "life":i+1,"heartbeat_confirmed":True,"fuel_l":10.+i*.03,
            "sun_elevation":-15.,
            "mode":4,"setpoint_pct":setting,"rooms_expected":1,
            "rooms":{"climate.synthetic":{"action":"heating","target":21.5,"temp":21.}},
        }))
    return samples


class WiloComparisonTest(unittest.TestCase):
    def test_comparison_through_hydraulic_report_uses_disjoint_cycles(self):
        tracker=hydraulic.Tracker()
        high=points(800,65.)
        for _,sample in high:
            sample["flow"]=2.8
            sample["electric_pump_w"]=41.
        tracker.cycles=[hydraulic.summarize_cycle(p,INITIAL)
                        for p in (points(0,55.),high,points(1600,55.))]
        result=tracker.report(1900)["wilo_comparison"]
        self.assertEqual(result["eligible_cycles"],3)
        pair,=result["comparisons"]
        self.assertEqual(pair["pairs"],1)
        self.assertEqual(pair["median_high_minus_low"]["flow"],.4)
        self.assertEqual(pair["median_high_minus_low"]["electric_pump_w"],6.)
        self.assertFalse(result["causal"])
        self.assertFalse(result["control"])
        self.assertNotIn("wilo_observation",tracker.report(1900)["recent_cycles"][0])

    def test_rejects_lost_heartbeat_reset_and_changing_demand(self):
        for changes in ({"heartbeat_confirmed":False},{"life":0},{"setpoint_pct":60.},
                        {"rooms":{"climate.synthetic":{"action":"idle","target":21.5,"temp":21.3}}}):
            with self.subTest(changes=changes):
                samples=points(0,55.)
                samples[1][1].update(changes)
                cycle=hydraulic.summarize_cycle(samples,INITIAL)
                self.assertIsNone(cycle["wilo_observation"])
                self.assertEqual(wilo.comparisons([cycle])["eligible_cycles"],0)

    def test_rejects_ecs_mismatched_weather_settings_and_legacy_cycles(self):
        baseline=hydraulic.summarize_cycle(points(0,55.),INITIAL)
        variants=hydraulic.summarize_cycle(points(800,65.),INITIAL)
        for field,value in (("context","ecs_active"),("electric_ecs_context","unknown"),
                            ("wilo_observation",None),("fuel_coverage",.85)):
            with self.subTest(field=field):
                other={**variants,field:value}
                self.assertEqual(wilo.comparisons([baseline,other])["eligible_cycles"],1)
        distant=copy.deepcopy(variants)
        distant["observed_means"]["outdoor"]=11.
        self.assertEqual(wilo.comparisons([baseline,distant])["comparisons"],[])
        different_demand=copy.deepcopy(variants)
        different_demand["wilo_observation"]["demand"][0][1]=22.
        self.assertEqual(wilo.comparisons([baseline,different_demand])["comparisons"],[])

    def test_distinguishes_initial_thermal_state_solar_context_and_cycle_length(self):
        baseline=hydraulic.summarize_cycle(points(0,55.),INITIAL)
        variant=hydraulic.summarize_cycle(points(800,65.),INITIAL)
        for field,value in (("initial",{"climate.synthetic":[.9,.1]}),
                            ("initial",{"climate.synthetic":[.5,.9]}),
                            ("solar",{"period":"day","elevation":30,"cloud":0})):
            with self.subTest(field=field,value=value):
                other=copy.deepcopy(variant)
                other["wilo_observation"][field]=value
                self.assertEqual(wilo.comparisons([baseline,other])["comparisons"],[])
        longer=points(800,65.)
        longer=[(800+i*180,sample) for i,(_,sample) in enumerate(longer)]
        self.assertEqual(wilo.comparisons([baseline,hydraulic.summarize_cycle(longer,INITIAL)])["comparisons"],[])

    def test_slope_requires_prior_samples_in_matching_regime(self):
        first=points(500,55.)[0][1]
        earlier=copy.deepcopy(first)
        earlier["rooms"]["climate.synthetic"]["temp"]=20.9
        self.assertAlmostEqual(wilo.initial_room_state(500,first,[(100,earlier)])["climate.synthetic"][1],.9)
        self.assertIsNone(wilo.initial_room_state(500,first,[(400,earlier)]))
        earlier["setpoint_pct"]=65
        self.assertIsNone(wilo.initial_room_state(500,first,[(100,earlier)]))
