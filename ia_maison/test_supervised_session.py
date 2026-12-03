from supervised_session import Snapshot, Supervisor, replace
import unittest
from datetime import datetime, timezone

def si(t):
    return datetime.fromtimestamp(t,timezone.utc).isoformat()
def snap(now=1000, target=21.5, changed=950, context="native", **kw):
    d=dict(room="climate.cuisine_2",observed_s=now,target_c=target,mode="auto",schedule_id="weekday-a",native_transition_s=6000,native_target_c=21.5,state_iso=si(changed),context_id=context,old_c_stopped_verified=True,foreign_override=False,in_auto_schedule=True,native_expiry_capability_verified=True)
    d.update(kw);return Snapshot(**d)
class FakeJournal:
    def __init__(self):
        self.record=None
        self.fail=False
        self.cas=[]
    def read(self):
        return self.record
    def compare_and_set(self,old,new):
        if self.fail or self.record!=old:return False
        self.record=new
        self.cas.append(new.phase)
        return True
class TestSupervised(unittest.TestCase):
    def setUp(self):
        self.j=FakeJournal()
        self.a=Supervisor(self.j,"operator","climate.cuisine_2")
    def begin(self,s=None,fallback=False):
        s=s or snap()
        return self.a.begin(s,1000,"one",("operator",s.room,s.context_id,s.state_iso,21.5,22.0,"one",fallback),accept_manual_fallback=fallback)
    def active(self):
        x=self.begin().ticket
        self.assertEqual(self.a.authorize_ticket(x,snap(1001),1001).status,"apply_sent_unconfirmed")
        changed=snap(1002,22,1002,"owned",owned_expiry_s=2200)
        self.assertEqual(self.a.readback(x,changed,1002,"owned").status,"active")
        return changed
    def restore(self,s,now,fallback=False):
        return self.a.restore(s,now,("operator",s.room,s.context_id,s.state_iso,22.0,21.5,"one",fallback))
    def test_explicit_intent_persisted_before_ticket_and_cap(self):
        self.assertEqual(self.a.watch(snap(),1000).status,"idle")
        x=self.begin()
        self.assertEqual(x.ticket.target_c,22)
        self.assertEqual(x.ticket.native_expiry_s,2200)
        self.assertEqual(self.j.cas,["apply_intent"])
        self.assertEqual(self.j.read().deadline_s,2200)
        self.assertEqual(self.j.read().restore_due_s,2140)
    def test_journal_failed_returns_no_ticket(self):
        self.j.fail=True; r=self.begin()
        self.assertEqual(r.status,"manual_attention")
        self.assertIsNone(r.ticket)
    def test_no_permission_no_start(self):
        self.assertIsNone(self.a.begin(snap(),1000,"one",None).ticket)
        self.assertIsNone(self.j.record)
    def test_imminent_transition_no_apply(self):
        self.assertIsNone(self.begin(snap(native_transition_s=1020)).ticket)
    def test_before_native_transition(self):
        x=self.begin(snap(native_transition_s=1400))
        self.assertEqual(x.ticket.native_expiry_s,1400)
        self.assertEqual(self.j.record.restore_due_s,1340)
    def test_stop_unknown_stale_non_native_or_external(self):
        for s in (snap(old_c_stopped_verified=None), snap(now=950), snap(mode="heat"), snap(foreign_override=True),snap(target=22),snap(in_auto_schedule=None),snap(native_target_c=19),snap(native_expiry_capability_verified=False),snap(room="climate.salon"),snap(state_iso="bad")):
            self.assertIsNone(self.begin(s).ticket,s)
    def test_state_conflict_even_same_temp_blocks(self):
        x=self.begin().ticket; s=snap(1001,changed=1001,context="manual")
        self.assertEqual(self.a.authorize_ticket(x,s,1001).status,"cancelled")
        self.assertEqual(self.j.cas,["apply_intent","cancelled"])
    def test_owner_and_single_ticket(self):
        x=self.begin().ticket
        self.assertIsNone(self.begin().ticket)
        b=Supervisor(self.j,"other","climate.cuisine_2")
        self.assertIsNone(b.authorize_ticket(x,snap(1001),1001).ticket)
        self.assertIsNotNone(self.a.authorize_ticket(x,snap(1001),1001).ticket)
        self.assertIsNone(self.a.authorize_ticket(x,snap(1001),1001).ticket)
    def test_tampering_does_not_consume_ticket(self):
        x=self.begin().ticket
        self.assertIsNone(self.a.authorize_ticket(replace(x,target_c=23),snap(1001),1001).ticket)
        self.assertEqual(self.j.record.phase,"apply_intent")
    def test_bad_readback_context(self):
        x=self.begin().ticket; self.a.authorize_ticket(x,snap(1001),1001)
        z=snap(1002,22,1002,"other",owned_expiry_s=2200)
        self.assertEqual(self.a.readback(x,z,1002,"ours").status,"manual_attention")
    def test_bad_readback_missing_expiry(self):
        x=self.begin().ticket; self.a.authorize_ticket(x,snap(1001),1001)
        self.assertEqual(self.a.readback(x,snap(1002,22,1002,"ours"),1002,"ours").status,"manual_attention")
    def test_verified_restore(self):
        s=replace(self.active(),observed_s=2145)
        self.assertEqual(self.a.watch(s,2145).status,"restore_due")
        x=self.restore(s,2145).ticket
        self.assertEqual(x.target_c,21.5)
        self.assertEqual(self.a.authorize_ticket(x,replace(s,observed_s=2146),2146).status,"restore_sent_unconfirmed")
        z=snap(2148,21.5,2148,"restored")
        self.assertEqual(self.a.readback(x,z,2148,"restored").status,"restored")
    def test_native_change_and_exact_same_numeric_override(self):
        s=replace(self.active(),observed_s=2145,context_id="foreign")
        self.assertEqual(self.restore(s,2145).status,"manual_attention")
    def test_old_c_returns_at_restore(self):
        s=replace(self.active(),observed_s=2145,old_c_stopped_verified=False)
        self.assertEqual(self.restore(s,2145).status,"manual_attention")
    def test_no_restore_at_or_after_deadline(self):
        s=replace(self.active(),observed_s=2200)
        r=self.restore(s,2200)
        self.assertIsNone(r.ticket)
        self.assertEqual(r.status,"manual_attention")
    def test_restart_blocks_pending_active_and_authorization_first(self):
        x=self.begin().ticket
        b=Supervisor(self.j,"operator","climate.cuisine_2")
        self.assertIsNone(b.authorize_ticket(x,snap(1001),1001).ticket)
        self.assertEqual(b.recover_after_restart().status,"manual_attention")
        self.j.record=None
        self.active()
        self.assertEqual(b.recover_after_restart().status,"manual_attention")
    def test_supervised_no_native_expiry_full_verified_cycle(self):
        raw=snap(native_expiry_capability_verified=False)
        x=self.begin(raw,True).ticket
        self.assertIsNone(x.native_expiry_s)
        self.assertTrue(x.accept_manual_fallback)
        self.assertEqual(self.j.record.deadline_s,2200)
        self.assertIsNotNone(self.a.authorize_ticket(x,replace(raw,observed_s=1001),1001).ticket)
        applied=snap(1002,22,1002,"owned",native_expiry_capability_verified=False)
        self.assertEqual(self.a.readback(x,applied,1002,"owned").status,"active")
        later=replace(applied,observed_s=2150)
        self.assertEqual(self.a.watch(later,2150).reason,"supervised_restore_due_manual_fallback_if_outage")
        self.assertIsNone(self.restore(later,2150,False).ticket)
        restore=self.restore(later,2150,True).ticket
        self.assertIsNotNone(self.a.authorize_ticket(restore,replace(later,observed_s=2151),2151).ticket)
        z=snap(2152,21.5,2152,"restored",native_expiry_capability_verified=False)
        self.assertEqual(self.a.readback(restore,z,2152,"restored").status,"restored")
    def test_supervised_explicit_bound_opt_in_and_tamper(self):
        s=snap(native_expiry_capability_verified=False)
        ack=("operator",s.room,s.context_id,s.state_iso,21.5,22.0,"one",False)
        self.assertIsNone(self.a.begin(s,1000,"one",ack,accept_manual_fallback=True).ticket)
        x=self.begin(s,True).ticket
        self.assertIsNone(self.a.authorize_ticket(replace(x,accept_manual_fallback=False),s,1001).ticket)
        b=Supervisor(self.j,"operator","climate.cuisine_2")
        self.assertEqual(b.recover_after_restart().status,"manual_attention")
        self.assertIsNone(b.authorize_ticket(x,s,1001).ticket)
    def test_clock_rollback(self):
        x=self.begin().ticket
        r=self.a.authorize_ticket(x,snap(990),990)
        self.assertIsNone(r.ticket)
        self.assertEqual(r.status,"cancelled")

if __name__ == '__main__':
    unittest.main()
