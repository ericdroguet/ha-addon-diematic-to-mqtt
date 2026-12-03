"""Synthetic classifier-level regression checks; never touches HA."""
import unittest
from thermal_episode import classify

def rows(*, temps=None, **kw):
    d=dict(room_age_s=0, policy_target_c=21.5, supply_c=63.69, return_c=58.19,
           flow_m3h=2.7,circuit_age_s=0,pump_on=True,thermostat_action="heating")
    d.update(kw)
    temps=temps if temps is not None else [20.5+i*.025 for i in range(17)]
    return [dict(d,t=1800+60*i,room_c=t) for i,t in enumerate(temps)]

CLEAR=dict(solar_gain=False,internal_gain=False,ac_active=False,window_open=False)
class Cases(unittest.TestCase):
    def test_hot_shared_only(self):
        r=classify(rows())
        self.assertEqual((r["demand"],r["circuit_availability"],r["local_emitter_evidence"]),("requested","available","unknown"))
        self.assertAlmostEqual(r["circuit_kw_estimated"],17.271,places=3)
        self.assertIsNone(r["room_kw"])
        self.assertEqual(r["phase"],"net_room_warming_source_unattributed")
        self.assertEqual(r["comfort_status"],"below_but_improving")
        self.assertFalse(any(r["training_eligible"].values()))

    def test_stale_global_shared_warm_water_not_an_observation(self):
        r=classify(rows(circuit_age_s=181))
        self.assertEqual(r["circuit_availability"],"unknown")
        self.assertIsNone(r["circuit_kw_estimated"])

    def test_n_not_a_position_measure(self):
        r=classify(rows(thermostat_action="N"))
        self.assertEqual(r["demand"],"unknown")
        self.assertEqual(r["local_emitter_evidence"],"unknown")

    def test_local_warmth_despite_no_request(self):
        r=classify(rows(thermostat_action="idle",emitter_surface_c=30,emitter_age_s=0,**CLEAR))
        self.assertEqual(r["demand"],"not_requested")
        self.assertEqual(r["phase"],"warm_local_emitter_with_circuit_supply")
        self.assertTrue(r["training_eligible"]["heat_gain"])
        self.assertIsNone(r["room_kw"])

    def test_mixed_solar_must_not_train_heat_gain(self):
        r=classify(rows(emitter_surface_c=30,emitter_age_s=0,solar_gain=True))
        self.assertIn("solar_gain",r["known_confounders"])
        self.assertFalse(r["training_eligible"]["heat_gain"])

    def test_known_local_probe_near_ambient(self):
        temps=[21.0-i*.02 for i in range(16)]
        r=classify(rows(temps=temps,pump_on=False,flow_m3h=0,emitter_surface_c=20.8,emitter_age_s=0,
                        emitter_ambient_c=20.8,outdoor_c=6,outdoor_age_s=0,**CLEAR))
        self.assertEqual(r["phase"],"passive_cooling_supported")
        self.assertTrue(r["training_eligible"]["passive_cooling"])
        self.assertEqual(r["comfort_status"],"below_and_declining")

    def test_cooling_is_not_natural_with_no_evidence(self):
        r=classify(rows(temps=[21.0-i*.02 for i in range(16)],pump_on=False,flow_m3h=0))
        self.assertEqual(r["phase"],"net_room_cooling_cause_unattributed")
        self.assertFalse(r["training_eligible"]["passive_cooling"])

    def test_warm_off_without_edge_is_not_residual(self):
        r=classify(rows(pump_on=False,flow_m3h=0,emitter_surface_c=31,emitter_age_s=0,**CLEAR))
        self.assertEqual(r["phase"],"warm_emitter_after_pump_off_origin_unknown")

    def test_residual_requires_observed_decay_and_prior_circuit_flow(self):
        a=rows(emitter_surface_c=33,emitter_age_s=0,**CLEAR)
        for i,r in enumerate(a[-4:]):
            r.update(pump_on=False,flow_m3h=0,emitter_surface_c=33-i)
        r=classify(a)
        self.assertEqual(r["phase"],"residual_emitter_heat_supported")
        self.assertTrue(r["training_eligible"]["residual"])

    def test_local_emitter_requires_distinct_source_reports(self):
        a=rows(emitter_surface_c=29,emitter_age_s=0,**CLEAR)
        for i,r in enumerate(a[-3:]):
            r["emitter_age_s"]=60*i
        r=classify(a)
        self.assertEqual(r["local_emitter_evidence"],"unknown")

    def test_flat_below_not_improving(self):
        r=classify(rows(temps=[20.5]*12))
        self.assertEqual(r["comfort_status"],"below_and_flat")

    def test_salon_tv_jump_then_reversal_excluded(self):
        a=rows(temps=[19.8]*6 + [20.1,20.6,21.0,21.4,22.0] +
                    [22.0-i*(1.6/15) for i in range(1,16)],emitter_surface_c=30,emitter_age_s=0,**CLEAR)
        r=classify(a)
        self.assertEqual(r["phase"],"transient_excluded")
        self.assertFalse(any(r["training_eligible"].values()))
        self.assertEqual(r["comfort_status"],"below_trend_uncertain")

    def test_known_intervention_even_if_room_no_step(self):
        a=rows(emitter_surface_c=30,emitter_age_s=0,**CLEAR)
        a[5]["local_intervention"]=True
        self.assertEqual(classify(a)["phase"],"transient_excluded")

    def test_does_not_span_time_gap(self):
        a=rows()
        for r in a[-3:]:r["t"]+=600
        r=classify(a)
        self.assertEqual(r["sample_count"],3)
        self.assertEqual(r["room_trend"],"unknown")
        self.assertEqual(r["comfort_status"],"below_trend_uncertain")

    def test_bad_timestamps_rejected(self):
        a=rows()
        a[2]["t"]=a[1]["t"]
        with self.assertRaises(ValueError):classify(a)

    def test_off_pump_with_positive_flow_conflicting(self):
        self.assertEqual(classify(rows(pump_on=False))["circuit_availability"],"contradictory")

    def test_no_setpoint_is_no_comfort_claim(self):
        self.assertEqual(classify(rows(policy_target_c=None))["comfort_status"],"unknown")

class DeliveryDiagnostic(unittest.TestCase):
    def flat(self,**kwargs):
        return rows(temps=[20.5]*17,**kwargs)

    def test_hot_circuit_cool_emitter_supports_local_shortfall_only(self):
        r=classify(self.flat(emitter_surface_c=20.7,emitter_age_s=0,**CLEAR))
        self.assertEqual(r["delivery_diagnostic"],"local_delivery_shortfall_supported")
        self.assertFalse(any(r["training_eligible"].values()))

    def test_same_circuit_no_probe_suggests_checks_only(self):
        r=classify(self.flat())
        self.assertEqual(r["delivery_diagnostic"],"check_local_delivery_or_room_losses")

    def test_available_local_warmth_is_not_local_shortfall(self):
        r=classify(self.flat(emitter_surface_c=28,emitter_age_s=0))
        self.assertEqual(r["delivery_diagnostic"],"check_local_delivery_or_room_losses")

    def test_no_flow_or_cold_is_circuit_nondelivery_not_underproduction(self):
        for args in ({"flow_m3h":0},{"supply_c":21,"return_c":20.7},{"pump_on":False,"flow_m3h":0}):
            self.assertEqual(classify(self.flat(**args))["delivery_diagnostic"],"circuit_delivery_not_demonstrated")

    def test_unknown_or_contradictory_hydraulics(self):
        for args in ({"flow_m3h":None},{"circuit_age_s":181},{"pump_on":False}):
            self.assertEqual(classify(self.flat(**args))["delivery_diagnostic"],"unknown_hydraulic_evidence")

    def test_a_single_good_hydraulic_sample_cannot_classify_episode(self):
        a=self.flat(circuit_age_s=181)
        a[-1]["circuit_age_s"]=0
        self.assertEqual(classify(a)["delivery_diagnostic"],"unknown_hydraulic_evidence")

    def test_improving_idle_intermittent_or_intervened_not_diagnosed(self):
        a=self.flat()
        a[-3]["thermostat_action"]="idle"
        for seq in (a,rows(),self.flat(thermostat_action="idle"),self.flat(local_intervention=True)):
            self.assertEqual(classify(seq)["delivery_diagnostic"],"not_assessable_for_this_episode")

if __name__=="__main__":
    unittest.main()
