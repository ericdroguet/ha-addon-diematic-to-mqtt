import datetime,tempfile,unittest
from pathlib import Path
from active_control import *
from unittest.mock import patch
from test_house_control import put_flow_proof
from wilo_flow_proof import FLOW_PROOF
NOW=datetime.datetime(2026,12,3,14,0,tzinfo=PARIS).timestamp()
def row(s,a=None):return {'s':s,'q':'ok','age':0,'a':a or {}}
def make(temp=22):
    r={e:row('auto',{'current_temperature':temp,'temperature':21.5,'hvac_action':'idle'}) for e in ROOMS}
    r.update({'sensor.diematic_read_confirmation':{**row(NOW),'proof_status':'live'},'binary_sensor.hot_water_pump':row('off'),'binary_sensor.zone_c_pump':row('on'),'sensor.zone_c_departure_temp':row(50),'sensor.ext_temp':row(4),'select.meylan_house_mode':row('schedule'),'sensor.meylan_house_state':row('at_home')});return r
class Fake:
    def __init__(self):self.target=BASE;self.rev='a';self.rows=make();self.posts=[];self.allowed=True;self.fail=False;self.apply=True;self.raw={}
    def sample(self,now,seq,**attrs):
        self.raw={FLOW:{'state':'2.4'}}
        put_flow_proof(self.raw,now,seq,**attrs)
        return self.raw
    def snapshot(self):return {'target':self.target,'rev':self.rev,'rows':self.rows,'mode':'AUTO','raw_rows':self.raw}
    def clear(self):return self.allowed
    def write(self,t):
        self.posts.append(t)
        if self.apply:self.target=t;self.rev+= 'x'
        if self.fail:raise OSError()
class Test(unittest.TestCase):
    def setUp(self):self.tmp=tempfile.TemporaryDirectory();self.p=Path(self.tmp.name)/'state.json';self.f=Fake();self.c=Controller(self.p,self.f,True)
    def tearDown(self):self.tmp.cleanup()
    def warm(self,c=None):
        c=c or self.c
        for i in range(16):
            now=NOW-900+i*60
            c.step(self.f.rows,now,raw_rows=self.f.sample(now,i+1))
    def test_action_and_recovery(self):
        self.warm();self.assertEqual(self.f.posts,[LOW]);self.c.step(self.f.rows,NOW+60);self.assertEqual(self.c.state['phase'],'active');self.f.rows=make(20);self.c.step(self.f.rows,NOW+120);self.assertEqual(self.f.posts,[LOW,BASE]);self.c.step(self.f.rows,NOW+180);self.assertEqual(self.c.state['phase'],'idle')
    def test_disabled_no_writes(self):self.c.enabled=False;self.warm();self.assertEqual(self.f.posts,[])
    def test_deficit_no_reduction(self):self.f.rows=make(20);self.warm();self.assertEqual(self.f.posts,[])
    def test_missing_room_blocks(self):del self.f.rows[ROOMS[0]];self.warm();self.assertEqual(self.f.posts,[])
    def test_old_writer_blocks(self):self.f.allowed=False;self.warm();self.assertEqual(self.f.posts,[])
    def test_manual_target_preserved(self):self.f.target=24;self.warm();self.assertEqual(self.f.posts,[])
    def test_restart_no_repeat(self):self.warm();c=Controller(self.p,self.f,True);c.step(self.f.rows,NOW+60);self.assertEqual(self.f.posts,[LOW]);self.assertEqual(c.state['phase'],'active')
    def test_ambiguous_never_retry(self):self.f.apply=False;self.f.fail=True;self.warm();self.c.step(self.f.rows,NOW+240);self.assertEqual(self.c.state['phase'],'blocked');self.assertEqual(self.f.posts,[LOW])
    def test_external_change_preserved(self):self.warm();self.c.step(self.f.rows,NOW+60);self.f.target=23.5;self.f.rev='external';self.c.step(make(20),NOW+120);self.assertEqual(self.f.posts,[LOW]);self.assertEqual(self.c.state['phase'],'blocked')
    def test_ecs_blocks_reduction(self):self.f.rows['binary_sensor.hot_water_pump']=row('on');self.warm();self.assertEqual(self.f.posts,[])
    def test_timeout_returns(self):self.warm();self.c.step(self.f.rows,NOW+60);self.c.step(self.f.rows,NOW+MAX_TRIAL+60);self.assertEqual(self.f.posts,[LOW,BASE])


    def prime(self):
        for i in range(15):
            now=NOW-900+i*60
            self.c.step(self.f.rows,now,raw_rows=self.f.sample(now,i+1))

    def test_numeric_sensor_alone_cannot_authorize_new_step(self):
        self.prime()
        raw=self.f.sample(NOW,16)
        raw.pop(FLOW_PROOF)
        view=self.c.step(self.f.rows,NOW,raw_rows=raw)
        self.assertEqual(view["decision"]["blocked"],"debit_c_non_confirme")
        self.assertEqual(self.f.posts,[])

    def test_mismatch_on_final_reread_requires_two_later_distinct_acquisitions(self):
        self.prime()
        raw=self.f.sample(NOW,16)
        good=self.f.snapshot()
        bad={**good,"raw_rows":{**raw,FLOW:{"state":"3.1"}}}
        with patch.object(self.f,"snapshot",side_effect=[good,bad]):
            self.c.step(self.f.rows,NOW,raw_rows=raw)
        self.assertEqual(self.f.posts,[])
        # Re-delivery of the old acquisition or duplicates of the first new
        # acquisition cannot supply the pair required after interruption.
        self.c.step(self.f.rows,NOW+10,raw_rows=raw)
        first=self.f.sample(NOW+20,17)
        self.c.step(self.f.rows,NOW+20,raw_rows=first)
        self.c.step(self.f.rows,NOW+40,raw_rows=first)
        self.assertEqual(self.f.posts,[])
        self.c.step(self.f.rows,NOW+60,raw_rows=self.f.sample(NOW+55,18))
        self.assertEqual(self.f.posts,[LOW])

    def test_session_change_on_final_read_cannot_authorize_an_existing_decision(self):
        self.prime()
        raw=self.f.sample(NOW,16)
        old=self.f.snapshot()
        session="bbbbbbbb000040008000000000000002"
        changed=self.f.sample(NOW+1,1,session=session)
        new=self.f.snapshot()
        self.c.clock=lambda:NOW+1
        with patch.object(self.f,"snapshot",side_effect=[old,new]):
            self.c.step(self.f.rows,NOW,raw_rows=raw)
        self.assertEqual(self.f.posts,[])
        self.c.clock=None
        self.c.step(self.f.rows,NOW+10,raw_rows=changed)
        self.assertEqual(self.f.posts,[])
        self.c.step(self.f.rows,NOW+60,raw_rows=self.f.sample(NOW+55,2,session=session))
        self.assertEqual(self.f.posts,[LOW])

    def test_expiry_during_prewrite_old_controller_check_blocks_post(self):
        self.prime()
        raw=self.f.sample(NOW-5,16)
        self.c.clock=lambda:NOW
        checks=[]
        def external_clear():
            checks.append(True)
            if len(checks)==2:
                self.c.clock=lambda:NOW+116
            return True
        with patch.object(self.f,"clear",side_effect=external_clear):
            self.c.step(self.f.rows,NOW,raw_rows=raw)
        self.assertEqual(self.f.posts,[])

    def test_failed_ha_snapshot_invalidates_even_a_still_fresh_cached_proof(self):
        self.prime()
        raw=self.f.sample(NOW,16)
        with patch.object(self.f,"snapshot",side_effect=OSError("snapshot unavailable")):
            self.c.step(self.f.rows,NOW,raw_rows=raw)
        self.c.step(self.f.rows,NOW+10,raw_rows=raw)
        self.c.step(self.f.rows,NOW+20,raw_rows=self.f.sample(NOW+20,17))
        self.assertEqual(self.f.posts,[])
        self.c.step(self.f.rows,NOW+40,raw_rows=self.f.sample(NOW+38,18))
        self.assertEqual(self.f.posts,[LOW])

    def test_owned_return_with_no_flow_proof_after_restart(self):
        self.warm()
        self.c.step(self.f.rows,NOW+60)
        c=Controller(self.p,self.f,True)
        self.f.raw={}
        self.f.rows=make(20)
        c.step(self.f.rows,NOW+120)
        self.assertEqual(self.f.posts,[LOW,BASE])
        c.step(self.f.rows,NOW+180)
        self.assertEqual(c.state['phase'],'idle')

class HTTPTest(unittest.TestCase):
    def test_exact_ha_service(self):
        requests=[]
        class Response:
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def geturl(self):return requests[-1].full_url
            def getcode(self):return 200
        def open_request(req,timeout):requests.append(req);return Response()
        b=Backend('test-token',lambda:([],{}),opener=open_request)
        b.write(LOW)
        self.assertEqual(requests[0].full_url,'http://supervisor/core/api/services/number/set_value')
        self.assertEqual(json.loads(requests[0].data),{'entity_id':DAY,'value':LOW})
        self.assertRaises(ValueError,b.write,25)
        self.assertEqual(len(requests),1)
    def test_unknown_post_even_if_target_changes_not_claimed(self):
        with tempfile.TemporaryDirectory() as d:
            f=Fake();f.fail=True;c=Controller(Path(d)/'state.json',f,True)
            for i in range(16):
                now=NOW-900+i*60
                c.step(f.rows,now,raw_rows=f.sample(now,i+1))
            self.assertEqual(f.target,LOW);c.step(f.rows,NOW+240)
            self.assertEqual(c.state['phase'],'blocked');self.assertEqual(f.posts,[LOW])
    def test_archive_seed_uses_contiguous_measures(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);f=Fake();c=Controller(p/'state.json',f,True)
            with gzip.open(p/'obs-test.jsonl.gz','wt') as out:
                for i in range(16):out.write(json.dumps({'ts':NOW-960+i*60,'entities':f.rows})+'\n')
            c.seed(p,NOW)
            for i in range(3):
                now=NOW+60*i
                c.step(f.rows,now,raw_rows=f.sample(now,i+1))
                self.assertEqual(f.posts,[LOW] if i==2 else [])
