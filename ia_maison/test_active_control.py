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


def circuit_rows(supply=44, return_temp=36, flow=1.6):
    rows = make()
    rows.update({
        'sensor.zone_c_departure_temp': row(supply),
        'sensor.zone_c_target_temp': row(44),
        hydraulic.D: row(supply),
        hydraulic.R: row(return_temp),
        hydraulic.P + 'debit_estime': row(flow),
        hydraulic.P + 'compteur_vie_module': row(100),
        hydraulic.P + 'erreurs_consecutives': row(0),
        hydraulic.P + 'code_defaut_wilo': row(0),
        'binary_sensor.zone_c_valve_open_command': row('off'),
        'binary_sensor.zone_c_valve_close_command': row('off'),
    })
    return rows


class HeatingScenarios(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'state.json'
        self.backend = Fake()
        self.control = Controller(self.path, self.backend, enabled=True, allow_boost=True)
        self.tracker = hydraulic.Tracker()
        self.rows = circuit_rows()
        self.backend.rows = self.rows

    def room(self, eid, temperature, action='heating', age=0):
        self.rows[eid] = {**row('auto', {'temperature': 21.5,
            'current_temperature': temperature, 'hvac_action': action}), 'age': age}

    def tick(self, minute):
        now = NOW + 60 * minute
        self.rows[hydraulic.P + 'compteur_vie_module']['s'] = 100 + minute
        sample = self.tracker.observe(now, self.rows, {}, self.control.boot)
        return self.control.step(self.rows, now, hydraulics=sample)['decision']

    def test_one_cold_room_with_hot_water_preserves_central_setting(self):
        for minute in range(16):
            self.room(ROOMS[0], 19.8)
            decision = self.tick(minute)
        self.assertEqual(decision['reason'], 'deficit_local_circuit_alimente')
        self.assertEqual(self.backend.posts, [])

    def test_two_cold_rooms_with_insufficient_flow_preserve_central_setting(self):
        self.rows[hydraulic.P + 'debit_estime']['s'] = .08
        for minute in range(16):
            for eid in ROOMS[:2]:
                self.room(eid, 19.8)
            decision = self.tick(minute)
        self.assertEqual(decision['reason'], 'distribution_hydraulique_suspecte')
        self.assertEqual(self.backend.posts, [])

    def test_distributed_deficit_recovers_even_with_one_missing_room(self):
        del self.rows[ROOMS[-1]]
        for minute in range(16):
            for eid in ROOMS[:2]:
                self.room(eid, 20.1, age=20 * 60)
            self.tick(minute)
        self.assertEqual(self.backend.posts, [HIGH])
        self.tick(16)
        self.assertEqual(self.control.state['phase'], 'active')

        # A first-order room response to the increase in water temperature.
        temp = 20.1
        for minute in range(17, 75):
            temp += (22.5 - temp) / 30
            for eid in ROOMS[:2]:
                self.room(eid, temp, 'heating' if temp < 21.5 else 'idle')
            self.tick(minute)
        self.assertGreater(temp, 21.5)
        self.assertEqual(self.backend.posts, [HIGH, BASE])
        self.assertEqual(self.control.state['last_outcome']['comparable_rooms'], 2)

    def test_solar_gain_preserves_margin_during_lower_water_request(self):
        # Solar gain raises temperature while the room thermostats remain idle.
        temp = 21.7
        for minute in range(46):
            temp += ((22.0 if self.backend.target == LOW else 22.4) - temp) / 25
            for eid in ROOMS:
                self.room(eid, temp, 'idle', age=12 * 60)
            self.tick(minute)
        self.assertEqual(self.backend.posts, [LOW])
        self.assertGreaterEqual(temp, 21.5)

    def test_power_outage_preserves_owned_trial_and_defers_restore_during_ecs(self):
        for minute in range(17):
            self.tick(minute)
        self.assertEqual(self.backend.posts, [LOW])
        self.control = Controller(self.path, self.backend, enabled=True)
        self.tracker = hydraulic.Tracker()
        self.rows['binary_sensor.hot_water_pump']['s'] = 'on'
        self.tick(90)
        self.assertEqual(self.backend.posts, [LOW])
        self.rows['binary_sensor.hot_water_pump']['s'] = 'off'
        self.tick(91)
        self.assertEqual(self.backend.posts, [LOW, BASE])
        self.assertIsNone(self.control.state['last_outcome']['mean_room_change_c'])

    def test_hot_supply_case_from_architecture_notes(self):
        self.rows['sensor.zone_c_departure_temp']['s'] = 58.1
        self.rows[hydraulic.D]['s'] = 58.1
        self.rows[hydraulic.P + 'debit_estime']['s'] = 2.4
        for minute in range(16):
            for eid, value in zip(
                ('climate.salon_tv', 'climate.cuisine_2', 'climate.sejour', 'climate.entree'),
                (20.4, 21.2, 21.3, 21.4),
            ):
                self.room(eid, value)
            decision = self.tick(minute)
        self.assertEqual(decision['reason'], 'deficit_local_circuit_alimente')
        self.assertEqual(self.backend.posts, [])

    def test_boost_requires_explicit_installation_authorization(self):
        self.control.allow_boost = False
        for minute in range(16):
            for eid in ROOMS[:2]:
                self.room(eid, 19.8)
            decision = self.tick(minute)
        self.assertEqual(decision['reason'], 'plafond_hausse_non_autorise')
        self.assertEqual(self.backend.posts, [])

    def test_expired_wilo_telemetry_prevents_a_boost(self):
        for minute in range(16):
            for eid in ROOMS[:2]:
                self.room(eid, 19.8)
            self.rows[hydraulic.D]['age'] = 300
            self.tick(minute)
        self.assertEqual(self.backend.posts, [])

    def test_known_schedule_prevents_reduction_before_comfort_change(self):
        schedule = {day: [] for day in inertia.DAYS}
        local = datetime.datetime.fromtimestamp(NOW, PARIS)
        schedule[inertia.DAYS[local.weekday()]] = ['14:30-20:00']
        for minute in range(16):
            for eid in ROOMS:
                self.room(eid, 21.7, 'idle', age=300)
            self.rows[ROOMS[0]]['a'].update(
                schedule=schedule, room_state='Normal',
                at_home_setpoint=22.5, away_setpoint=21.5,
            )
            decision = self.tick(minute)
        self.assertEqual(decision['rooms'][ROOMS[0]]['future_goal'], 22.5)
        self.assertEqual(self.backend.posts, [])

    def test_ecs_becoming_active_on_final_read_prevents_dispatch(self):
        for minute in range(15):
            self.tick(minute)
        original = self.backend.snapshot
        calls = 0

        def snapshot():
            nonlocal calls
            calls += 1
            if calls == 2:
                self.rows['binary_sensor.hot_water_pump']['s'] = 'on'
            return original()

        self.backend.snapshot = snapshot
        self.tick(15)
        self.assertEqual(self.backend.posts, [])
