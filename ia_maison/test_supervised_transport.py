import datetime as dt
import json
import unittest
from unittest.mock import patch
from urllib import error

import supervised_transport as st

ROOM=st.ROOM
OLD=st.OLD_REGULATOR
BEFORE="01ARZ3NDEKTSV4RRFFQ69G5FAV"
OWN="01ARZ3NDEKTSV4RRFFQ69G5FAW"
OTHER="01ARZ3NDEKTSV4RRFFQ69G5FAX"

def iso(t):
    return dt.datetime.fromtimestamp(t,dt.timezone.utc).isoformat()

class Response:
    def __init__(self,url,value,code=200,headers=None,raw=None):
        self.url=url; self.value=value; self.code=code; self.headers=headers or {}; self.raw=raw
    def __enter__(self):return self
    def __exit__(self,*_):return False
    def getcode(self):return self.code
    def geturl(self):return self.url
    def read(self,n):return (self.raw if self.raw is not None else json.dumps(self.value).encode())[:n]

class Fake:
    def __init__(self):
        self.now=1000
        self.edge=990
        self.reported=1000
        self.target=21.5
        self.context=BEFORE
        self.mode="auto"
        self.room_state="Normal"
        self.room_mode="schedule"
        self.house_mode="schedule"
        self.house_state="at_home"
        self.schedule={d:["06:00-22:00"] for d in st._DAYS}
        self.old_state="stopped"
        self.old_boot="manual"
        self.old_slug=OLD
        self.calls=[]
        self.post_response=None
        self.post_failure=False
        self.redirect=False
        self.duplicate=False
        self.age=None

    def state(self,e,val,attrs=None):
        return {"entity_id":e,"state":val,"attributes":attrs or {},"context":{"id":self.context},
                "last_updated":iso(self.edge),"last_reported":iso(self.reported)}

    def open(self,req,timeout):
        self.calls.append((req.get_method(),req.full_url,req.data,timeout))
        url=req.full_url
        if self.redirect:
            return Response("http://not-supervisor/test",{})
        if req.get_method()=="POST":
            if self.post_failure:
                raise RuntimeError("sensitive exception: secret.mock.token")
            return Response(url,self.post_response)
        if url==st._OLD_URL:
            return Response(url,{"result":"ok","data":{"slug":self.old_slug,"state":self.old_state,"boot":self.old_boot}},
                            headers={"Age":self.age} if self.age is not None else None)
        if url==st._ROOM_URL:
            if self.duplicate:
                return Response(url,None,raw=b'{"entity_id":"climate.salon_tv","entity_id":"climate.salon_tv"}')
            return Response(url,self.state(ROOM,self.mode,{"room_state":self.room_state,
                "temperature":self.target,"current_temperature":21.1,"at_home_setpoint":21.5,
                "away_setpoint":19,"schedule":self.schedule}))
        for label,known,entity in st._MODE_URLS:
            if url==known:return Response(url,self.state(entity,getattr(self,label)))
        raise AssertionError("unexpected path")

    @property
    def posts(self):
        return [r for r in self.calls if r[0]=="POST"]

class TestTransport(unittest.TestCase):
    def setUp(self):
        self.f=Fake()
        self.t=st.SupervisedTransport("secret.mock.token",lambda:True,self.f.open,lambda:self.f.now)

    def prior(self):
        result=self.t.read_room(ROOM)
        self.assertIsNotNone(result)
        return result

    def post(self):
        self.f.post_response=[self.f.state(ROOM,"auto",{"temperature":22})|{"context":{"id":OWN}}]
        return self.t.set_temperature(ROOM,22,self.prior())

    def seen(self,context=OWN,observed=1040,reported=1040,edge=1001,target=22):
        self.f.now=observed; self.f.reported=reported; self.f.edge=edge; self.f.context=context; self.f.target=target

    def test_default_no_call_and_guard_must_be_boolean(self):
        for guard in (None,lambda:1,lambda:False):
            t=st.SupervisedTransport("secret.mock.token",guard,self.f.open,lambda:self.f.now)
            self.assertEqual(t.set_temperature(ROOM,22,None).status,"denied")
        self.assertEqual(self.f.calls,[])

    def test_allow_only_salon_and_two_targets(self):
        for e,v in (("climate.cuisine_2",22),("climate.salon_tv/../service",22),(ROOM,23),
                    (ROOM,False),(ROOM,"22"),(ROOM,float("nan")),(ROOM,float("inf"))):
            self.assertEqual(self.t.set_temperature(e,v,None).status,"denied")
        self.assertIsNone(self.t.read_room("climate.cuisine_2"))
        self.assertEqual(self.f.calls,[])

    def test_reject_nonfixed_endpoint_method_and_payload_even_internally(self):
        for method,url,data in (
                ("POST",st._OLD_URL,{"entity_id":ROOM,"temperature":22}),
                ("POST",st._SERVICE_URL,{"entity_id":ROOM,"temperature":22,"hvac_mode":"auto"}),
                ("GET","http://supervisor/core/api/states",None),
                ("GET","http://external.example/",None),
                ("POST",st._SERVICE_URL,{"entity_id":"climate.cuisine_2","temperature":22})):
            self.assertEqual(self.t._request(method,url,data),(None,None))
        self.assertEqual(self.f.calls,[])

    def test_token_header_injection_is_not_used(self):
        t=st.SupervisedTransport("bad\nheader",lambda:True,self.f.open,lambda:self.f.now)
        self.assertIsNone(t.read_room(ROOM))
        self.assertEqual(self.f.calls,[])

    def test_real_opener_disables_redirect(self):
        self.assertIsNone(st._NoRedirect().redirect_request(None,None,302,"m",{},"http://evil.invalid"))

    def test_wrong_url_or_cache_age_rejects_stop_proof(self):
        self.f.redirect=True
        self.assertFalse(self.t.old_regulator_stopped())
        self.f.redirect=False
        self.f.age="1"
        self.assertFalse(self.t.old_regulator_stopped())

    def test_stop_proof_rejects_starting_or_wrong_slug(self):
        old=self.prior()
        for state,slug in (("unknown",OLD),("starting",OLD),("started",OLD),("stopped","same_prefix_fake")):
            self.f.old_state=state;self.f.old_slug=slug
            self.assertEqual(self.t.set_temperature(ROOM,22,old).status,"denied")
        self.assertEqual(self.f.posts,[])

    def test_requires_manual_boot_on_old_regulator(self):
        old=self.prior()
        self.f.old_boot="auto"
        self.assertEqual(self.t.set_temperature(ROOM,22,old).status,"denied")
        self.assertEqual(self.f.posts,[])

    def test_native_room_and_house_states_required(self):
        old=self.prior()
        for k,v in (("mode","heat"),("room_mode","manual"),("house_mode","pause"),
                    ("house_state","boost"),("room_state","OpenWindow")):
            before=getattr(self.f,k);setattr(self.f,k,v)
            self.assertEqual(self.t.set_temperature(ROOM,22,old).status,"stale_or_ambiguous")
            setattr(self.f,k,before)
        self.assertEqual(self.f.posts,[])

    def test_schedule_pinned_no_override_of_concurrent_edit(self):
        old=self.prior()
        self.f.schedule["monday"]=["07:00-22:00"]
        self.assertEqual(self.t.set_temperature(ROOM,22,old).status,"stale_or_ambiguous")
        self.f.schedule["monday"]=["06:00-22:00"]
        self.f.edge=999
        self.f.context=OTHER # same displayed target, distinguish changed epoch
        self.assertEqual(self.t.set_temperature(ROOM,22,old).status,"stale_or_ambiguous")
        self.assertEqual(self.f.posts,[])

    def test_stale_report_and_malformed_schedule_rejected(self):
        self.f.now=1250
        self.assertIsNone(self.t.read_room(ROOM))
        self.f.now=1000
        self.f.schedule["tuesday"]=["06:00-22:00","20:00-23:00"]
        self.assertIsNone(self.t.read_room(ROOM))
        self.f.schedule["tuesday"]=["06:00-24:00"]
        self.assertIsNotNone(self.t.read_room(ROOM))
        self.f.duplicate=True
        self.assertIsNone(self.t.read_room(ROOM))

    def test_revoked_after_preflight_no_post(self):
        self.t._guard=iter([True,False]).__next__
        self.assertEqual(self.t.set_temperature(ROOM,22,self.prior()).status,"denied")
        self.assertEqual(self.f.posts,[])

    def test_post_is_exact_and_result_alone_is_never_confirmation(self):
        r=self.post()
        self.assertEqual(r.status,"dispatch_accepted")
        self.assertEqual(r.context_id,OWN)
        self.assertFalse(r.physical_confirmed)
        self.assertEqual(self.f.posts,[("POST",st._SERVICE_URL,b'{"entity_id": "climate.salon_tv", "temperature": 22.0}',4)])
        self.assertEqual(self.t.verify_target(ROOM,22,r.snapshot,r.issued_at,r.context_id).status,"verification_pending")

    def test_timeout_unknown_never_echoes_credentials_and_never_retries(self):
        self.f.post_failure=True
        r=self.post()
        self.assertEqual(r.status,"dispatch_unknown")
        self.assertNotIn("secret",repr(r))
        self.assertEqual(len(self.f.posts),1)

    def test_confirm_new_state_only_with_same_causal_context(self):
        r=self.post()
        self.seen()
        v=self.t.verify_target(ROOM,22,r.snapshot,r.issued_at,r.context_id)
        self.assertEqual(v.status,"ha_observed")
        self.assertFalse(v.physical_confirmed)
        self.seen(OTHER)
        self.assertEqual(self.t.verify_target(ROOM,22,r.snapshot,r.issued_at,r.context_id).status,"ha_observed_unattributed")
        self.assertEqual(self.t.verify_target(ROOM,22,r.snapshot,r.issued_at).status,"ha_observed_unattributed")

    def test_fast_context_confirmation_is_flagged_optimistic_not_physical(self):
        r=self.post()
        self.seen(observed=1007,reported=1006,edge=1006)
        o=self.t.verify_target(ROOM,22,r.snapshot,r.issued_at,r.context_id)
        self.assertEqual(o.status,"ha_observed")
        self.assertTrue(o.optimistic_window)
        self.assertFalse(o.physical_confirmed)

    def test_mutated_target_or_missing_report_is_not_verified(self):
        r=self.post()
        self.seen(target=22.5)
        self.assertEqual(self.t.verify_target(ROOM,22,r.snapshot,r.issued_at,r.context_id).status,"stale_or_ambiguous")
        self.seen(reported=999,edge=999)
        self.assertEqual(self.t.verify_target(ROOM,22,r.snapshot,r.issued_at,r.context_id).status,"stale_or_ambiguous")
        self.seen(edge=999)
        self.assertEqual(self.t.verify_target(ROOM,22,r.snapshot,r.issued_at,r.context_id).status,"stale_or_ambiguous")

    def test_service_context_from_more_than_one_matching_entity_is_ambiguous(self):
        a=self.f.state(ROOM,"auto",{"temperature":22})|{"context":{"id":OWN}}
        self.f.post_response=[a,a]
        r=self.t.set_temperature(ROOM,22,self.prior())
        self.assertEqual(r.status,"dispatch_accepted")
        self.assertIsNone(r.context_id)
        self.assertEqual(len(self.f.posts),1)

    def test_noop_does_not_send_room_command(self):
        r=self.t.set_temperature(ROOM,21.5,self.prior())
        self.assertEqual(r.status,"unchanged")
        self.assertEqual(self.f.posts,[])

if __name__=="__main__":
    unittest.main()
