import datetime,tempfile,unittest
from pathlib import Path
from active_control import *
NOW=datetime.datetime(2026,12,3,14,0,tzinfo=PARIS).timestamp()
def row(s,a=None):return {'s':s,'q':'ok','age':0,'a':a or {}}
def make(temp=22):
    r={e:row('auto',{'current_temperature':temp,'temperature':21.5,'hvac_action':'idle'}) for e in ROOMS}
    r.update({'sensor.diematic_read_confirmation':{**row(NOW),'proof_status':'live'},'binary_sensor.hot_water_pump':row('off'),'binary_sensor.zone_c_pump':row('on'),'sensor.zone_c_departure_temp':row(50),'sensor.ext_temp':row(4),'select.meylan_house_mode':row('schedule'),'sensor.meylan_house_state':row('at_home')});return r
class Fake:
    def __init__(self):self.target=BASE;self.rev='a';self.rows=make();self.posts=[];self.allowed=True;self.fail=False;self.apply=True
    def snapshot(self):return {'target':self.target,'rev':self.rev,'rows':self.rows,'mode':'AUTO'}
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
        for i in range(16):c.step(self.f.rows,NOW-900+i*60)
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
            for i in range(16):c.step(f.rows,NOW-900+i*60)
            self.assertEqual(f.target,LOW);c.step(f.rows,NOW+240)
            self.assertEqual(c.state['phase'],'blocked');self.assertEqual(f.posts,[LOW])
    def test_archive_seed_uses_contiguous_measures(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);f=Fake();c=Controller(p/'state.json',f,True)
            with gzip.open(p/'obs-test.jsonl.gz','wt') as out:
                for i in range(16):out.write(json.dumps({'ts':NOW-960+i*60,'entities':f.rows})+'\n')
            c.seed(p,NOW);c.step(f.rows,NOW);self.assertEqual(f.posts,[LOW])
