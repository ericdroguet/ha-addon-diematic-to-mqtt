from arbiter import Decision, choose, FakeBackend, rehearsal
import unittest

ROOM="cuisine"
def good(**overrides):
    s=dict.fromkeys(("input_fresh","demand_complete","departure_confirmed","circuit_safe","owner_clear","native_stable","confounders_clear"),True)
    s.update(circuit_c_writer_stopped_verified=True,manual_intervention=False,ecs_active=False,control_paused=False,now_s=1000,departure_c=51,approved_departure_ceiling_c=58,deficit_rooms=[ROOM],hydraulics="reliable_warm_circulation",room_c=20.5,comfort_objective_c=21.5,local_target_c=21.5,approved_local_ceiling_c=24,locally_eligible_room=ROOM,native_or_manual_override=False,deficit_sustained=True)
    s.update(overrides)
    return s
class TestPolicy(unittest.TestCase):
    def after(self, **kw):
        base=dict(episode_ownership_verified=True,local_target_c=23,now_s=2200,progress_still_inadequate=True,minimum_stage_dwell_elapsed=True,episode=dict(room=ROOM,restore_target=21.5, verified_target=23,started_s=1000,deadline_s=4600))
        base.update(kw);return good(**base)
    def test_morning(self):
        self.assertEqual(choose(good(departure_c=66.5,control_paused=True,room_c=20.9,confounders_clear=None)).lever,"hold")
    def test_clean_progression(self):
        self.assertEqual(choose(good()),Decision("local_danfoss","hypothetical_step",ROOM,22,21.5,4600))
        self.assertEqual(choose(self.after()),Decision("local_danfoss","hypothetical_step",ROOM,24,21.5,4600))
    def test_no_escalation_when_warming(self):
        self.assertEqual(choose(self.after(progress_still_inadequate=False)).lever,"hold")
    def test_restore_even_with_no_deficit(self):
        for x in (self.after(room_c=21.5,deficit_rooms=[]),self.after(now_s=4600)):
            self.assertEqual(choose(x),Decision("local_danfoss","restore_intent_only",ROOM,21.5,21.5,4600))
    def test_dispatch_conflicts_block_even_restore(self):
        for kw in (dict(owner_clear=False),dict(native_stable=False),dict(manual_intervention=True),dict(local_target_c=24),dict(native_or_manual_override=True)):
            self.assertEqual(choose(self.after(room_c=21.6,**kw)).lever,"hold")
    def test_wilo_before_central(self):
        x=good(deficit_rooms=[ROOM,"salon"],hydraulics="reliable_distribution_fault",broad_deficit_proven=True,local_delivery_verified=True,central_headroom_verified=True)
        self.assertEqual(choose(x).lever,"investigate_wilo_distribution")
    def test_central_requires_broad_evidence(self):
        self.assertEqual(choose(good(deficit_rooms=[ROOM,"salon"])).lever,"hold")
        x=good(deficit_rooms=[ROOM,"salon"],broad_deficit_proven=True,local_delivery_verified=True,central_headroom_verified=True)
        self.assertEqual(choose(x).lever,"hold")
        x["hydraulics"]="reliable_flow_supply_insufficient"
        self.assertEqual(choose(x).lever,"central_circuit_c")
        self.assertEqual(rehearsal(FakeBackend(self.fake()),choose(x),None,self.fake(),1001),"held")
    def test_unisolated_local_hold(self):
        x=good(circuit_c_writer_stopped_verified=False)
        self.assertEqual(choose(x).reason,"old_c_writer_not_verified_stopped")
        x["circuit_c_override_aware_verified"]=True
        self.assertEqual(choose(x).lever,"hold")
    def test_old_writer_unknown_blocks_two_nonlocal_paths(self):
        for hydraulic in ("reliable_distribution_fault","reliable_flow_supply_insufficient"):
            x=good(deficit_rooms=[ROOM,"salon"],hydraulics=hydraulic,broad_deficit_proven=True,local_delivery_verified=True,central_headroom_verified=True,circuit_c_writer_stopped_verified=None)
            self.assertEqual(choose(x).reason,"old_c_writer_not_verified_stopped")
    def test_old_writer_return_blocks_restore_and_fake_dispatch(self):
        for stopped in (False,None):
            d=choose(self.after(now_s=4600,circuit_c_writer_stopped_verified=stopped))
            self.assertEqual(d.reason,"manual_attention_restore_unverified:old_c_writer_not_verified_stopped")
            self.assertIsNone(d.target)
            proposal=choose(good())
            state=self.fake(circuit_c_writer_stopped_verified=stopped)
            fake=FakeBackend(state)
            self.assertEqual(rehearsal(fake,proposal,self.confirm(proposal,state),state,1001),"held")
            self.assertEqual(fake.writes,[])
    def test_never_adopt_preexisting_boost(self):
        self.assertEqual(choose(good(local_target_c=22)).lever,"hold")
        x=self.after(local_target_c=22)
        x["episode"]["verified_target"]=22
        self.assertEqual(choose(x).target,23)
    def test_expired_unverified_handoff(self):
        for kw in (dict(owner_clear=False),dict(native_stable=False),dict(manual_intervention=True),dict(departure_c=60)):
            d=choose(self.after(now_s=4600,**kw))
            self.assertEqual(d.lever,"hold")
            self.assertTrue(d.reason.startswith("manual_attention_restore_unverified:"))
            self.assertIsNone(d.target)
    def test_bad_evidence(self):
        for kw in (dict(input_fresh=False),dict(departure_confirmed=False),dict(approved_local_ceiling_c=None),dict(approved_local_ceiling_c=21.5),dict(deficit_rooms=[{}]),dict(ecs_active=None),dict(hydraulics=None),dict(departure_c=float("nan")),dict(departure_c=58)):
            self.assertEqual(choose(good(**kw)).lever,"hold",kw)
    def fake(self,**kw):
        s=dict(room=ROOM,revision=8,target=21.5,owner="test_operator",native_mode="auto",restore_verifiable=True,circuit_c_writer_stopped_verified=True)
        s.update(kw);return s
    def confirm(self,d,s):
        return d.room,d.target,s["revision"],s["native_mode"],s["target"],d.deadline_s
    def test_fake_confirmation_readback(self):
        d=choose(good());s=self.fake();b=FakeBackend(s)
        self.assertEqual(rehearsal(b,d,self.confirm(d,s),s,1001),"rehearsed_verified")
        self.assertEqual(rehearsal(b,d,self.confirm(d,s),s,1001),"held")
        self.assertEqual(b.writes,[22])
    def test_fake_missing_confirmation_race_and_failed_readback(self):
        d=choose(good());s=self.fake()
        b=FakeBackend(s);self.assertEqual(rehearsal(b,d,None,s,1001),"held")
        b.state["revision"]=9;self.assertEqual(rehearsal(b,d,self.confirm(d,s),s,1001),"held")
        s_bad=self.fake(restore_verifiable=False);b=FakeBackend(s_bad);self.assertEqual(rehearsal(b,d,self.confirm(d,s_bad),s_bad,1001),"held")
        b=FakeBackend(s,fail_readback=True);self.assertEqual(rehearsal(b,d,self.confirm(d,s),s,1001),"ambiguous_stop")
        self.assertEqual(rehearsal(b,d,self.confirm(d,s),s,1001),"held")
        self.assertEqual(b.writes,[22])
    def test_fake_verified_restore_only_with_confirmed_lease(self):
        d=choose(self.after(now_s=4600));s=self.fake(target=23);b=FakeBackend(s)
        self.assertEqual(rehearsal(b,d,self.confirm(d,s),s,4600),"held")
        s=self.fake(target=23,verified_lease_deadline=4600);b=FakeBackend(s)
        self.assertEqual(rehearsal(b,d,self.confirm(d,s),s,4600),"rehearsed_verified")
        self.assertEqual(b.writes,[21.5])

if __name__ == '__main__':
    unittest.main()
