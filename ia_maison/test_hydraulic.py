import datetime as dt
import gzip
import json
from pathlib import Path
import tempfile
import unittest
import app
import hydraulic as h

ROOM='climate.cuisine_2'
PROFILE={ROOM:{'area_m2':50,'controlled_emitters':2,'manual_emitters':1}}

def row(v,age=0,attrs=None):return {'q':'ok','s':v,'age':age,'a':attrs or {}}

def snapshot(i,burner=0,boiler=55,dep=53,ret=49,flow=3,ecs=0,stage2=0,target=21.5,action='heating',fuel=None,life=None):
    p=h.P; b=h.B
    return {p+'debit_estime':row(flow),p+'compteur_vie_module':row(i if life is None else life),p+'erreurs_consecutives':row(0),p+'code_defaut_wilo':row(0),
            p+'mode_regulation_brut':row(4),p+'consigne_bus_relative':row(45),p+'hauteur_manometrique':row(4.5),p+'vitesse_moteur':row(2500),p+'puissance_electrique':row(80),
            h.D:row(dep),h.R:row(ret),'sensor.boiler_temp':row(boiler),'sensor.ext_temp':row(2.5),
            'sensor.zone_c_departure_temp':row(dep),'sensor.zone_c_target_temp':row(54),
            b+'burner_stage1_command':row('on' if burner else 'off'),b+'burner_stage2_command':row('on' if stage2 else 'off'),
            b+'zone_c_pump':row('on'),b+'hot_water_pump':row('on' if ecs else 'off'),b+'zone_c_valve_open_command':row('off'),b+'zone_c_valve_close_command':row('off'),
            'switch.chauffe_eau':row('off'),'sensor.chauffe_eau_puissance':row(0),'sensor.fioul_suivi_fin_total':row(100+i*.05 if fuel is None else fuel),
            ROOM:row('auto',attrs={'temperature':target,'current_temperature':20.5+i*.001,'hvac_action':action})}

class TestHydraulic(unittest.TestCase):
    def test_complete_realistic_cycle(self):
        tr=h.Tracker()
        temps=[55,55.1,54.7,57,60.8,64,67.8,69.7,72.5,74.7,75.6,75.2,73.7,71.5,68.9,64.8,60,57.2]
        for i,temp in enumerate(temps):
            r=snapshot(i,burner=int(1<=i<=6 or i==17),boiler=temp,dep=62.1 if i==6 else 53,ret=47.1 if i==6 else 49,flow=3.5 if i==6 else 3)
            if i in (1,2):r[h.B+'zone_c_valve_open_command']=row('on')
            if i in (6,7):r[h.B+'zone_c_valve_close_command']=row('on')
            tr.observe(60*i,r,PROFILE,'boot')
        c=tr.cycles[0]
        self.assertEqual((c['on_s'],c['off_s'],c['duration_s']),(360,600,960))
        self.assertEqual(c['boiler_peak_c'],75.6);self.assertAlmostEqual(c['post_cut_rise_c'],5.9)
        self.assertEqual(c['peak_after_stop_s'],180);self.assertEqual(c['context'],'heating_only')
        self.assertEqual(c['valve_command_seconds']['open'],120);self.assertEqual(c['valve_command_seconds']['close'],120)
        self.assertEqual(c['heat_coverage'],1);self.assertAlmostEqual(c['trace'][5]['kw'],61.0575)
        self.assertEqual(sum(v['seconds'] for v in c['phase'].values()),960)
        self.assertAlmostEqual(c['fuel_l_observed'],.8)
    def test_two_stages_and_mixed_ecs(self):
        tr=h.Tracker()
        for i,(a,b,e) in enumerate([(0,0,0),(1,0,0),(0,1,1),(0,0,1),(1,0,0)]):
            tr.observe(i*60,snapshot(i,a,ecs=e,stage2=b),PROFILE,'b')
        c=tr.cycles[0];self.assertEqual(c['on_s'],120);self.assertEqual(c['context'],'mixed');self.assertEqual(c['stage_command_seconds']['01'],60)
    def test_unknown_burner_breaks_cycle(self):
        tr=h.Tracker()
        for i,b in enumerate([0,1,1,0,1]):
            r=snapshot(i,b)
            if i==2:r[h.B+'burner_stage2_command']['q']='unavailable'
            tr.observe(i*60,r,PROFILE,'b')
        self.assertFalse(tr.cycles);self.assertEqual(tr.totals['discarded_cycles'],1)
    def test_restart_and_gap_never_bridge(self):
        tr=h.Tracker()
        for i,t,b,boot in [(0,0,0,'a'),(1,60,1,'a'),(2,120,0,'b'),(3,180,1,'b'),(4,360,0,'b'),(5,420,1,'b')]:tr.observe(t,snapshot(i,b),PROFILE,boot)
        self.assertFalse(tr.cycles);self.assertEqual(tr.totals['discarded_cycles'],2);self.assertEqual(tr.totals['observed_seconds'],180)
    def test_frozen_heartbeat_invalidates_power(self):
        tr=h.Tracker()
        for i in range(8):s=tr.observe(i*60,snapshot(i,life=min(i,1)),PROFILE,'b')
        self.assertIsNone(s['kw']);self.assertFalse(s['heartbeat_confirmed'])
    def test_fault_and_old_shelly(self):
        tr=h.Tracker();tr.observe(0,snapshot(0),PROFILE,'b')
        r=snapshot(1);r[h.P+'code_defaut_wilo']=row(1)
        self.assertIsNone(tr.observe(60,r,PROFILE,'b')['kw'])
        r=snapshot(2);r[h.D]['age']=181
        self.assertIsNone(tr.observe(120,r,PROFILE,'b')['kw'])
    def test_real_mqtt_static_reports_with_live_heartbeat(self):
        tr=h.Tracker()
        for i in range(3):
            r=snapshot(i)
            for k in ('erreurs_consecutives','code_defaut_wilo','mode_regulation_brut','consigne_bus_relative'):r[h.P+k]['age']=14*3600
            s=tr.observe(i*60,r,PROFILE,'b')
        self.assertIsNotNone(s['kw']);self.assertEqual(s['mode'],4);self.assertEqual(s['wilo_static_quality'],'corroborated_not_individually_confirmed')
        r[h.P+'code_defaut_wilo']['q']='unavailable';r[h.P+'compteur_vie_module']['s']=3
        self.assertIsNone(tr.observe(180,r,PROFILE,'b')['kw'])
    def test_nonmonotonic_timestamp_after_restart(self):
        tr=h.Tracker()
        for i in range(4):tr.observe(i*60,snapshot(i),PROFILE,'b')
        restored=h.Tracker(tr.state());s=restored.observe(120,snapshot(4),PROFILE,'c')
        self.assertIsNone(s['kw']);self.assertEqual(s['power_blockers'],['non_monotonic_timestamp']);self.assertEqual(restored.totals,tr.totals)
    def test_observed_residual_full_window(self):
        tr=h.Tracker();m=h.Candidate();profiles={ROOM:{'area_m2':50,'controlled_emitters':2,'manual_emitters':0}}
        for i in range(70):
            r=snapshot(i,action='heating' if i<5 else 'idle');r['sun.sun']=row('below_horizon',attrs={'elevation':-12})
            r[ROOM]['a']['current_temperature']=20.5+max(0,.15-abs(i-15)*.01)
            s=tr.observe(i*60,r,profiles,'b');out=m.observe(i*60,r,profiles,app.features(r),s,{})
        residual=out[ROOM]['observed_residual'];self.assertEqual(residual['windows'],1);self.assertGreater(residual['mean_peak_rise_c'],0);self.assertGreater(residual['mean_peak_delay_min'],0)
    def test_negative_not_counted_as_positive(self):
        tr=h.Tracker()
        for i in range(3):tr.observe(i*60,snapshot(i,dep=40,ret=45),PROFILE,'b')
        self.assertEqual(tr.totals['positive_kwh'],0);self.assertAlmostEqual(tr.totals['signed_kwh'],-1.163*3*5/60)
    def test_fuel_reset_and_unknown_heat(self):
        tr=h.Tracker()
        for i,b in enumerate([0,1,1,0,1]):
            r=snapshot(i,b,fuel=1 if i>=3 else 100+i*.05)
            if i==2:r[h.D]['q']='unavailable'
            tr.observe(i*60,r,PROFILE,'b')
        c=tr.cycles[0];self.assertEqual(c['fuel_counter_discontinuities'],1);self.assertLess(c['fuel_coverage'],1);self.assertLess(c['heat_coverage'],1)
    def test_mixing_bounds_and_valve_conflict(self):
        r=snapshot(1,boiler=70,dep=55,ret=40);r[h.B+'zone_c_valve_open_command']=row('on');r[h.B+'zone_c_valve_close_command']=row('on')
        s=h.sample(r,PROFILE);self.assertEqual(s['mix_proxy'],.5);self.assertEqual(s['valve_command'],'conflict')
        self.assertIsNone(h.sample(snapshot(1,boiler=43,dep=42,ret=40),PROFILE)['mix_proxy'])
        self.assertIsNone(h.sample(snapshot(1,boiler=50,dep=55,ret=40),PROFILE)['mix_proxy'])
    def test_target_change_is_not_burner_cycle(self):
        tr=h.Tracker()
        for i,b in enumerate([0,1,1,0,1]):tr.observe(i*60,snapshot(i,b,target=19 if i<2 else 21.5,action='idle' if i<2 else 'heating'),PROFILE,'b')
        c=tr.cycles[0];self.assertEqual(c['room_target_changes'],1);self.assertEqual(c['room_action_changes'],1);self.assertEqual(c['room_target_events'][0]['room'],ROOM)
    def test_windows_survive_gap_and_reload(self):
        tr=h.Tracker()
        for i in range(3):tr.observe(i*60,snapshot(i),PROFILE,'b')
        tr.observe(300,snapshot(3),PROFILE,'b');self.assertEqual(tr.report(300)['hydraulic_windows_hours']['1']['valid_minutes'],1)
        restored=h.Tracker(tr.state());restored.observe(360,snapshot(4),PROFILE,'c')
        self.assertEqual(restored.report(360)['hydraulic_windows_hours']['24']['valid_minutes'],1)
    def test_candidate_learning_and_paired_reference(self):
        tr=h.Tracker();m=h.Candidate()
        for i in range(70):
            r=snapshot(i);s=tr.observe(i*60,r,PROFILE,'b')
            out=m.observe(i*60,r,PROFILE,app.features(r),s,{ROOM:{'prediction_30min':20.5}})
        self.assertGreaterEqual(out[ROOM]['samples'],2);self.assertEqual(out[ROOM]['samples'],out[ROOM]['paired_samples']);self.assertFalse(out[ROOM]['validated']);self.assertEqual(len(m.rooms[ROOM]['w']),18)
    def test_candidate_gap_and_target_change_abandon_pending(self):
        tr=h.Tracker();m=h.Candidate()
        for i in range(45):
            r=snapshot(i,target=21.5 if i<20 else 19);s=tr.observe(i*60,r,PROFILE,'b');m.observe(i*60,r,PROFILE,app.features(r),s,{})
        self.assertEqual(m.rooms[ROOM]['n'],0)
        m.reset();self.assertFalse(m.pending)
    def test_replay_dedup_boot_and_persistence(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);start=1700002800;hour=dt.datetime.fromtimestamp(start,dt.timezone.utc).strftime('%Y%m%d-%H')
            p=root/f'obs-{hour}-a.jsonl.gz'
            events=[{'ts':start+i*60,'boot':'a','entities':snapshot(i,b)} for i,b in enumerate([0,1,1,0,1,0,1])]
            with gzip.open(p,'wt') as f:
                for e in events+[events[2]]:f.write(json.dumps(e)+'\n')
            report=h.replay(root,PROFILE,start+3600,app.features,app.atomic_json)
            self.assertEqual(report['samples'],6);self.assertEqual(report['duplicates'],2);self.assertEqual(report['complete_cycles'],1)
            saved,error=h.read_state(root/'hydraulic_replay.json');self.assertIsNone(error);self.assertEqual(saved['tracker']['totals']['complete_cycles'],1)
            self.assertTrue(p.exists())
    def test_corrupt_state_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'state.json';p.write_text('{broken');o,error=h.read_state(p);self.assertTrue(error);self.assertEqual(o,{});self.assertEqual(p.read_text(),'{broken')

class TestEnergyValidation(unittest.TestCase):
    def test_paired_excess_screen_and_boundary(self):
        intervals=[(i*60,(i+1)*60,0.3,0.02,55.,55.) for i in range(60)]
        v=h.paired_balance(intervals,3600,1)
        self.assertAlmostEqual(v['apparent_kwh_per_l'],15)
        self.assertEqual(v['status'],'above_fuel_energy_screen')
        self.assertFalse(v['efficiency_valid'])
        intervals[-1]=(*intervals[-1][:-1],65.)
        self.assertEqual(h.paired_balance(intervals,3600,1)['status'],'boiler_storage_boundary_uncertain')
    def test_partial_window_no_extrapolation(self):
        v=h.paired_balance([(0,60,.3,.02,55,55)],60,1)
        self.assertEqual(v['signed_heat_kwh_raw'],.3)
        self.assertEqual(v['status'],'insufficient_paired_coverage')
        self.assertAlmostEqual(v['coverage'],1/60)
    def test_same_valid_intervals_only_and_restart(self):
        tr=h.Tracker()
        for i in range(8):
            r=snapshot(i,ecs=int(i==3),fuel=1 if i>=6 else 100+i*.05)
            if i==4:r[h.D]['q']='unavailable'
            tr.observe(i*60,r,PROFILE,'boot')
        self.assertEqual(len(tr.balance_window),2)
        self.assertEqual(h.Tracker(tr.state()).balance_window,tr.balance_window)
    def test_stale_static_data_not_promoted(self):
        r=snapshot(1);r['switch.chauffe_eau']=row('off',60000);r['sensor.chauffe_eau_puissance']=row(0,60000);r['sensor.boiler_max_temp']=row(75,60000)
        s=h.sample(r,PROFILE)
        self.assertIsNone(s['electric']);self.assertIsNone(s['electric_w']);self.assertIsNone(s['boiler_max'])
        self.assertEqual(s['electric_last_known']['value'],'off');self.assertEqual(s['boiler_max_last_known']['value'],75)
    def test_short_cycle_jitter(self):
        tr=h.Tracker()
        for i,b in enumerate([0,1,1,1,1,0,1]):tr.observe(i*60.001,snapshot(i,b),PROFILE,'boot')
        self.assertEqual(tr.report(361)['cycles_24h']['heating_only']['short_on_le_4min'],1)

if __name__=='__main__':unittest.main()
