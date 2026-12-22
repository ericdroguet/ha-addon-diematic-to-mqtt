import unittest
from unittest.mock import Mock, patch
import test_pilot
import test_circuit_c as fixture
import house_control as h
import pilot
import policy_v21


class Adaptive(unittest.TestCase):
    def setUp(self):
        self.x = x = test_pilot.Range("test_down_and_restart")
        self.addCleanup(x.doCleanups)
        with patch.object(pilot,"ContinuousPilot",pilot.AdaptivePilot):
            x.setUp()
        x.backend.write = Mock(return_value=None)

    def room(self, eid, temp, action="heating"):
        self.x.rows["climate."+eid]["attributes"].update(current_temperature=temp,hvac_action=action)

    def begin(self):
        for minute in range(16):
            self.x.tick(minute)
            self.assertIsNone(self.x.house.error)
            if self.x.actions or self.x.backend.write.called:
                break
        return [v["target"] for v in self.x.actions]

    def test_down_confirm_and_restore(self):
        x=self.x
        self.assertEqual(self.begin(),[225])
        x.apply_command()
        x.tick(16)
        self.assertEqual(x.house.data["phase"],"active")
        self.room("bureau",20.9)
        x.tick(17)
        self.assertEqual([a["target"] for a in x.actions],[225,230])
        x.apply_command()
        x.tick(18)
        self.assertEqual(x.house.data["circuit_c"]["day"]["attempts"][-1]["setting"],22.5)

    def test_collective(self):
        self.room("cuisine_2",20.1)
        self.room("sejour",20.6)
        self.room("chambre_invite",23,"idle")
        self.assertEqual(self.begin(),[235])
        self.x.backend.write.assert_not_called()
        self.x.apply_command()
        self.x.tick(2)
        self.x.tick(3)
        self.assertEqual(self.x.house.data["phase"],"active")
        self.room("chambre_invite",23.3,"idle")
        self.x.tick(4)
        self.assertEqual(self.x.actions[-1]["target"],230)

    def test_sleep(self):
        self.x.rows[h.HOUSE_STATE]["state"]="asleep"
        self.room("chambre_octave",21.1)
        self.assertEqual(self.begin(),[])
        self.x.backend.write.assert_called_once_with("climate.chambre_octave",22.,21.5)

    def test_absence(self):
        self.x.rows[h.HOUSE_STATE]["state"]="away"
        self.assertEqual(self.begin(),[])
        self.x.backend.write.assert_not_called()

    def test_stale(self):
        def slow(rows,now):
            original(rows,now)
            rows["climate.chambre_invite"]["last_reported"]=fixture.iso(now-1500)
        original=fixture.advance
        with patch.object(fixture,"advance",side_effect=slow):
            self.assertEqual(self.begin(),[225])
            self.x.apply_command()
            self.x.tick(16)
            self.assertEqual(self.x.house.data["phase"],"active")

    def test_tenth_is_not_a_veto(self):
        self.room("bureau",21.4)
        self.assertEqual(self.begin(),[225])

    def test_manual(self):
        self.x.rows[h.DANFOSS["climate.chambre_invite"]]["state"]="manual"
        self.assertEqual(self.begin(),[])

    def test_flow(self):
        self.x.proof["zone_c_pump"]="off"
        self.assertEqual(self.begin(),[])

    def test_uncertainty(self):
        p={"zone":"climate.sejour","want":22.}
        memory=self.x.house.learn(p,{"at":self.x.origin,"result":"effet_non_mesurable"})
        self.assertIn("last_inconclusive",memory[h.trial_key(p["zone"],22.)])

    def test_no_energy_claim_without_baseline(self):
        self.room("sejour",21.7,"idle")
        x=self.x
        self.assertEqual(self.begin(),[225])
        x.apply_command()
        for minute in range(16,107):
            x.tick(minute)
        self.assertEqual(x.house.data["phase"],"idle")
        saved=x.house.data["circuit_c"]["day"]
        self.assertEqual(saved["validated"]["energy"],"non_concluant")
        self.assertEqual(saved["attempts"][-1]["outcome"],"non_concluant")
        self.assertIn("Bilan énergétique non concluant", saved["attempts"][-1]["result_note"])
        self.assertIn("Confort vérifié", x.house.data["events"][-1]["decision_note"])
        self.room("sejour",21.7,"idle")
        x.tick(107)
        self.assertEqual(x.house.last["adaptive_circuit"]["reason"],"marge_apres_essai_non_concluant")
        self.assertEqual(len(x.actions),1)

    def test_programme_and_slope(self):
        self.assertLess(policy_v21.delay(dict(gap=.5,slope_30m=-.1)),
                        policy_v21.delay(dict(gap=.5,slope_30m=.2)))
        self.room("sejour",21.5,"idle")
        self.room("cuisine_2",21.5,"idle")
        self.assertEqual(self.begin(),[])

    def test_critical_stale_then_one_report(self):
        original=fixture.advance
        def slow(rows,now):
            original(rows,now)
            rows[h.SALON]["last_reported"]=fixture.iso(now-1500)
        with patch.object(fixture,"advance",side_effect=slow):
            self.assertEqual(self.begin(),[])
        self.x.tick(16)
        self.assertEqual(self.x.house.last["adaptive_circuit"]["ambient_source_status"],"confirmee")
        for minute in range(17,32):
            self.x.tick(minute)
        self.assertEqual([a["target"] for a in self.x.actions],[225])

    def test_simultaneous_ecs(self):
        self.x.proof["hot_water_pump"]="on"
        self.assertEqual(self.begin(),[225])

    def check_gap(self, entity=None):
        x = self.x
        x.house.reference_poll = 30
        for half in range(29):
            x.tick(half/2)
        if entity:
            original = fixture.advance

            def stale(rows, now):
                original(rows, now)
                rows[entity]["last_reported"] = fixture.iso(now-1500)

            with patch.object(fixture, "advance", side_effect=stale):
                x.tick(14.5)
            self.assertTrue(x.house.last["adaptive_circuit"]["reference_paused"])
        x.tick(15)
        status = x.house.last["adaptive_circuit"]
        self.assertEqual(status["reference_unknown_s"], 60)
        self.assertEqual(status["reference_valid_s"], 840)
        self.assertEqual(status["trend_remaining_s"], 60)
        x.tick(15.5)
        self.assertEqual(x.actions, [])
        x.tick(16)
        self.assertIsNone(x.house.error)
        self.assertEqual([a["target"] for a in x.actions], [225])
        self.assertIn("Cuisine", x.house.data["events"][-1]["decision_note"])
        self.assertNotIn("circuit_published",x.house.reply()["session"])

    def test_isolated_icon_gap(self):
        self.check_gap(h.SALON)

    def test_isolated_secondary_gap(self):
        self.check_gap("climate.buanderie")

    def test_skipped_collection(self):
        self.check_gap()

    def test_no_boost_on_restored_value(self):
        self.room("sejour", 20.8)
        self.x.rows["climate.sejour"]["attributes"]["restored"] = True
        self.assertEqual(self.begin(), [])
        self.x.backend.write.assert_not_called()

    def test_no_boost_on_pump_fault(self):
        self.room("sejour", 20.8)
        self.x.rows[h.WILO+"code_defaut_wilo"]["state"] = "2"
        self.assertEqual(self.begin(), [])
        self.x.backend.write.assert_not_called()
        self.assertEqual(self.x.house.last["adaptive_circuit"]["reason"], "defaut_wilo_signale")

    def test_pause_absorbs_confirmation_and_does_not_stack_three_hours(self):
        x = self.x
        self.test_down_confirm_and_restore()
        saved = x.house.data["circuit_c"]["day"]
        self.assertIn("Bureau", saved["attempts"][-1]["return_note"])
        self.assertEqual(saved["retry_after"], x.origin+33*60)
        saved["retry_after"] = x.origin+18*60+h.RETRY_AFTER_POOR_S
        self.room("bureau", 21.8, "idle")
        for minute in range(19,33):
            x.tick(minute)
        self.assertEqual(x.house.last["adaptive_circuit"]["reason"], "pause_avant_nouvel_essai")
        self.assertEqual(x.house.last["adaptive_circuit"]["retry_after"], x.origin+33*60)
        x.tick(33)
        self.assertEqual(x.house.last["adaptive_circuit"]["reason"], "palier_refuse_dans_un_contexte_comparable")
        self.assertNotIn("Palier de", x.house.last["adaptive_circuit"]["decision_note"])
        self.assertEqual(len(x.actions), 2)

    def test_overheat_reversal_remembered_until_room_cools(self):
        x = self.x
        self.test_collective()
        x.apply_command()
        x.tick(5)
        saved = x.house.data["circuit_c"]["day"]
        self.assertIn("Chambre d’amis", saved["attempts"][-1]["return_note"])
        self.assertEqual(saved["attempts"][-1]["outcome"], "surchauffe_piece")
        x.house.inhibited_boost_rooms = set(h.DANFOSS)
        for minute in range(6,22):
            x.tick(minute)
        self.assertEqual(x.house.last["adaptive_circuit"]["reason"], "surchauffe_piece")
        self.assertEqual(len(x.actions), 2)
        self.room("chambre_invite", 21.7, "idle")
        x.tick(22)
        self.assertEqual([a["target"] for a in x.actions], [235,230,235])

    def test_changing_forecast_cannot_rewrite_prior_samples(self):
        rooms = {k:dict(gap=.9, action="heating", vote=True) for k in list(h.DANFOSS)[:4]}
        history = [(i*30, None, 2, rooms, None, 50, 50) for i in range(31)]
        info = policy_v21.choose(rooms, {}, None, 23., history, 0., {}, .5, {900: .5})
        self.assertEqual(info["reason"], "confirmation_tendance_c")
        self.assertEqual(info["trend_remaining_s"], 600)

    def test_filtered_raise_reserves_collective_action(self):
        x = self.x
        for k in ("cuisine_2", "sejour", "entree", "bureau", "chambre_octave", "chambre_adaline"):
            self.room(k, 20.6)
        for half in range(30):
            x.tick(half/2)
            self.assertEqual(x.house.last["adaptive_circuit"]["reason"], "confirmation_tendance_c")
            self.assertEqual(x.actions, [])
        x.tick(15)
        self.assertEqual([a["target"] for a in x.actions], [235])
        x.backend.write.assert_not_called()

    def test_late_result_updates_right_zone_without_reopening_session(self):
        x = self.x
        eid = "climate.sejour"
        order = {"eid":eid, "zone":eid, "before":21.5, "want":22., "start_temp":21.}
        trial = Mock(order=order)
        trial.evaluate.return_value = ({"at": x.origin, "result":"indetermine"}, True)
        x.house.post_return_trial = trial, x.origin+30
        with patch.object(x.house, "independent_local_allowed", return_value=True):
            x.house.observe_danfoss_after_return(x.rows, x.origin)
        mark = x.house.data["events"][-1]
        self.assertEqual((mark["zone"],mark["before"],mark["want"]), (eid,21.5,22.))
        self.assertEqual(x.house.data["learning"][h.trial_key(eid,22.)]["result"], "indetermine")
        self.assertNotIn("event_order",x.house.data)
        self.assertFalse(x.house.data.get("order"))

    def test_retained_return_preserves_prior_result(self):
        self.test_no_energy_claim_without_baseline()
        x = self.x
        self.room("bureau",21.)
        x.tick(108)
        self.assertEqual(x.actions[-1]["target"], 230)
        self.assertIn("Bureau", x.house.last["adaptive_circuit"]["decision_note"])
        self.assertFalse(x.house.last["adaptive_circuit"].get("alternative"))
        x.apply_command()
        x.tick(109)
        self.assertEqual(x.house.data["phase"], "idle")
        self.assertEqual(x.house.data["circuit_c"]["day"]["attempts"][-1]["outcome"], "non_concluant")

    def test_changed_measurement_at_send_cancels_arbitration(self):
        x = self.x
        self.room("sejour", 20.6)
        x.tick(0)
        original = x.house.plan

        def recheck(rows, clean, now, *, record=True):
            if not record:
                self.room("cuisine_2", 19.8)
            return original(rows,clean,now,record=record)

        with patch.object(x.house, "plan", side_effect=recheck):
            x.tick(1)
        self.assertIsNone(x.house.error)
        self.assertEqual(x.house.last["dispatch_blocker"], "decision_modifiee_a_la_relecture")
        x.backend.write.assert_not_called()
        self.assertFalse(x.actions)

    def trial_with_gap(self, eid=h.WATER_OUT):
        from copy import deepcopy
        x=self.x
        self.assertEqual(self.begin(),[225])
        x.apply_command()
        x.tick(16)
        self.assertEqual(x.house.data["phase"], "active")
        now = x.last_tick+30
        fixture.advance(x.rows,now)
        x.deliver_flow(now)
        x.rows[eid].update(state="unknown", last_updated=fixture.iso(now-4))
        second=deepcopy(x.rows)
        fixture.advance(second,now+6)
        second[eid].update(state="52" if eid == h.WATER_OUT else "48",last_updated=fixture.iso(now+1))
        return now, second

    def retry_trial(self, now, second, *, stop=False):
        x=self.x
        read = Mock(return_value=list(second.values()))
        stopping = Mock()
        stopping.wait.return_value=stop
        batch=pilot.app.retry_trial_snapshot(list(x.rows.values()), x.house, read, stopping,
                                             Mock(side_effect=[now,now+6]))
        stopping.wait.assert_called_once_with(6)
        if stop:
            read.assert_not_called()
            return
        read.assert_called_once_with()
        as_rows = {r["entity_id"]:r for r in batch}
        x.last_tick=now+6
        x.house.step(as_rows,{},now+6,reread=lambda:as_rows)
        self.assertIsNone(x.house.error)

    def test_isolated_shelly_drop_recovers_without_second_step(self):
        now, second = self.trial_with_gap()
        deadline = self.x.house.data["order"]["end"]
        self.retry_trial(now, second)
        self.assertEqual(self.x.house.data["phase"],"active")
        self.assertEqual(self.x.house.data["order"]["end"],deadline)
        self.assertEqual(len(self.x.actions),1)
        self.assertFalse(self.x.house.wilo_recovery_pending)

    def test_return_probe_also_rechecked(self):
        now, second = self.trial_with_gap(h.WATER_IN)
        self.retry_trial(now, second)
        self.assertEqual(self.x.house.data["phase"],"active")

    def test_persistent_shelly_drop_returns(self):
        now, second = self.trial_with_gap()
        second[h.WATER_OUT]["state"]="unknown"
        with self.assertLogs(pilot.app.LOG,level="WARNING"):
            self.retry_trial(now, second)
        self.assertEqual([a["target"] for a in self.x.actions], [225,230])
        self.assertEqual(self.x.house.data["phase"],"returning")

    def test_replayed_shelly_read_is_not_new_evidence(self):
        now, second = self.trial_with_gap()
        second[h.WATER_OUT]["last_updated"]=fixture.iso(now-10)
        with self.assertLogs(pilot.app.LOG,level="WARNING"):
            self.retry_trial(now, second)
        self.assertEqual(self.x.house.data["phase"],"returning")

    def test_restored_shelly_read_is_not_new_evidence(self):
        now, second = self.trial_with_gap()
        second[h.WATER_OUT]["attributes"]["restored"]=True
        with self.assertLogs(pilot.app.LOG,level="WARNING"):
            self.retry_trial(now, second)
        self.assertEqual(self.x.house.data["phase"],"returning")

    def test_change_during_shelly_retry_wins(self):
        now, second = self.trial_with_gap()
        second[h.PROOF]["attributes"]["zone_c_owners"].clear()
        self.retry_trial(now, second)
        self.assertEqual(self.x.house.data["phase"],"attention")
        self.assertEqual(len(self.x.actions),1)

    def test_no_retry_after_shutdown(self):
        now, second = self.trial_with_gap()
        self.retry_trial(now, second,stop=True)
        self.assertEqual(len(self.x.actions),1)

    def test_no_delay_on_fault_or_deadline(self):
        now, _ = self.trial_with_gap()
        x = self.x
        for key, values in ((h.WILO+"code_defaut_wilo", {"state":"2"}),
                            (h.DANFOSS["climate.sejour"], {"state":"manual"}),
                            (h.WATER_IN, {"state":"unknown"}),
                            (h.WATER_OUT, {"last_updated":fixture.iso(now-20)})):
            with self.subTest(key=key), patch.dict(x.rows[key],values):
                self.assertIsNone(x.house.retry_probe(x.rows,now))
        with patch.dict(x.proof,{"zone_c_owners":{}}):
            self.assertIsNone(x.house.retry_probe(x.rows,now))
        with patch.dict(x.proof,{"boiler_temp":75.}):
            self.assertIsNone(x.house.retry_probe(x.rows,now))
        with patch.dict(x.house.data["order"],{"end":now+80}):
            self.assertIsNone(x.house.retry_probe(x.rows,now))
        for phase in ("idle","pending","returning","attention"):
            with patch.dict(x.house.data,{"phase":phase}):
                self.assertIsNone(x.house.retry_probe(x.rows,now))
