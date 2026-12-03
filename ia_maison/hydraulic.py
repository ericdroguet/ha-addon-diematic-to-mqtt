"""Independent, read-only circuit-C observations and experimental learning.
All powers/energies use estimated Wilo flow; never equate demand to valve position.
"""
import collections
import datetime as dt
import gzip
import json
import math
import time
import thermal
import wilo_observation

P = 'sensor.wilo_circuit_c_'
D = 'sensor.shellyplusuni_c88a7beb1558_temperature_2'
R = 'sensor.shellyplusuni_c88a7beb1558_temperature'
B = 'binary_sensor.'
ROOM_MAX_AGE = 3600
MAX_GAP = 95  # minute samples; never join across a missing observation
TAUS = (5, 15, 30, 60)
MAX_CYCLES = 720
# Screening only: not a calibrated PCI, heat meter, or efficiency estimate.
FUEL_PCI_KWH_L = 10.0
BALANCE_ALERT_KWH_L = 10.5
SHORT_CYCLE_JITTER_S = 0.5
PHYSICAL_MODEL = {
    'boiler': 'GT226: burner stage commands heat the boiler; boiler temperature can keep rising after cutoff due to stored heat. Restart is a new cycle, not just an ON duration.',
    'mixing': 'Circuit C V3V mixes boiler hot water with return water to regulate supply. Open/close commands are not measured position. Mixing fraction is an ideal proxy only if temperatures represent the same hydraulic junction.',
    'pump': 'Wilo estimated flow/head/rpm and Shelly supply/return are synchronized by observation time; not calibrated or exact simultaneous measurement. Pump is understood to be on the mixed circuit return, topology to verify on site.',
    'rooms': 'Danfoss demand/action and target changes are separate from burner cycles. Manual radiators can emit heat without a thermostat request. No measured valve opening or per-room flow.',
    'ecs': 'DHW primary pump changes the hydraulic/boiler context; electric DHW is separate. Neither boiler fuel nor DHW energy can be allocated solely to circuit C.',
    'inertia': 'Room-specific fitted contributions from 5/15/30/60 minute decaying heat proxies compete with the existing model; coefficients do not identify a physical time constant.',
}


def num(x):
    try:
        v = float(x)
        return v if not isinstance(x, bool) and math.isfinite(v) else None
    except (ValueError, TypeError, OverflowError):
        return None


def fresh(rows, eid, age=180):
    r = rows.get(eid, {})
    a = num(r.get('age'))
    return r if r.get('q') == 'ok' and a is not None and -5 <= a <= age else None


def val(rows, eid, lo, hi, age=180):
    r = fresh(rows, eid, age)
    v = num(r.get('s')) if r else None
    return v if v is not None and lo <= v <= hi else None


def flag(rows, eid, age=180):
    r = fresh(rows, eid, age)
    return int(r['s'] == 'on') if r and r.get('s') in ('on', 'off') else None


def cached_value(rows, eid, lo=None, hi=None):
    """Last known value, with its source age. Never upgrade freshness."""
    r=rows.get(eid,{})
    v=r.get('s') if r.get('q')=='ok' else None
    if lo is not None:
        v=num(v)
        if v is not None and not lo<=v<=hi:v=None
    elif v not in ('on','off'):v=None
    return {'value':v,'age_seconds':num(r.get('age')),'quality':r.get('q','missing'),
            'report_source':r.get('report_source','unknown')}


def fuel_delta(a,b,seconds):
    if a is None or b is None:return None
    d=b-a
    return d if 0<=d<=8*seconds/3600+.08 else None


def paired_balance(intervals,now,hours):
    """Same observed intervals only, heating circuit active, primary ECS off.
    Raw estimates; exclude gaps and invalid fuel changes, never extrapolate.
    A ratio above PCI is a screening flag, not proof of a faulty instrument.
    """
    sec=heat=fuel=0.; first=last=None; n=0
    for a,b,kwh,liters,boiler_a,boiler_b in intervals:
        overlap=max(0.,min(b,now)-max(a,now-hours*3600))
        if overlap<=0 or b<=a:continue
        weight=overlap/(b-a)
        sec+=overlap;heat+=kwh*weight;fuel+=liters*weight;n+=1
        if n==1:first=boiler_a
        last=boiler_b
    coverage=min(1.,sec/(hours*3600))
    ratio=heat/fuel if fuel>=.1 else None
    drift=last-first if first is not None and last is not None else None
    status='insufficient_paired_coverage'
    if coverage>=.9 and fuel>=.5 and drift is not None and abs(drift)<=3:
        status='above_fuel_energy_screen' if ratio>BALANCE_ALERT_KWH_L else 'no_excess_detected_not_calibrated'
    elif coverage>=.9 and fuel>=.5:status='boiler_storage_boundary_uncertain'
    return {'hours':hours,'paired_minutes':sec/60,'coverage':coverage,'intervals':n,
            'signed_heat_kwh_raw':heat if sec else None,'fuel_l_estimated':fuel if sec else None,
            'fuel_energy_kwh_reference':fuel*FUEL_PCI_KWH_L if sec else None,
            'apparent_kwh_per_l':ratio,'boiler_boundary_delta_c':drift,'status':status,
            'calibrated':False,'efficiency_valid':False}


def sample(rows, profiles):
    def w(name, lo, hi, age=180):
        return val(rows, P + name, lo, hi, age)
    a, b = [flag(rows, B + 'burner_stage%d_command' % i) for i in (1, 2)]
    burner = int(bool(a or b)) if a is not None and b is not None else None
    dep, ret = val(rows, D, 0, 95), val(rows, R, 0, 95)
    flow = w('debit_estime', 0, 9.5)
    life = w('compteur_vie_module', 0, 1e12, 240)
    # HA MQTT last_reported can remain unchanged for hours for constant values.
    # Accept a known static state only alongside a changing module heartbeat and
    # fresh dynamic measurements. Never claim that heartbeat proves each value.
    static_names=('erreurs_consecutives','code_defaut_wilo','mode_regulation_brut','consigne_bus_relative')
    static_ages={name:num(rows.get(P+name,{}).get('age')) for name in static_names}
    err = w('erreurs_consecutives', 0, 10000, float('inf'))
    fault = w('code_defaut_wilo', 0, 10000, float('inf'))
    delta = dep-ret if dep is not None and ret is not None else None
    boiler = val(rows, 'sensor.boiler_temp', 0, 120)
    c_pump = flag(rows, B+'zone_c_pump')
    op, cl = flag(rows, B+'zone_c_valve_open_command'), flag(rows, B+'zone_c_valve_close_command')
    rooms = {}
    for eid in profiles:
        r = fresh(rows, eid, ROOM_MAX_AGE)
        if r is None: continue
        at = r.get('a', {})
        target, temp = num(at.get('temperature')), num(at.get('current_temperature'))
        action = at.get('hvac_action')
        if target is not None and temp is not None and 5 <= target <= 35 and 5 <= temp <= 35 and action in ('heating','idle','off'):
            rooms[eid] = {'target':target, 'temp':temp, 'action':action}
    # Ideal mixing proxy only, not a measured opening. Boiler sensor is not
    # necessarily the hot inlet of the mixer. Reject small denominators.
    mix = None
    if None not in (boiler, dep, ret) and boiler-ret >= 5 and ret <= dep <= boiler:
        mix = (dep-ret)/(boiler-ret)
    sun=fresh(rows,"sun.sun",1800)
    weather=fresh(rows,"weather.forecast_maison",7200)
    return {'burner':burner,'stage1':a,'stage2':b,'boiler':boiler,'supply':dep,'return':ret,
            'delta':delta,'flow':flow,'life':life,'err':err,'fault':fault,
            'raw_valid':None not in (flow, delta, life) and err == fault == 0 and -40 <= delta <= 50,
            'pump':c_pump,'ecs':flag(rows,B+'hot_water_pump'),
            'electric':flag(rows,'switch.chauffe_eau',600),
            'electric_w':val(rows,'sensor.chauffe_eau_puissance',0,10000,600),
            'electric_last_known':cached_value(rows,'switch.chauffe_eau'),
            'electric_w_last_known':cached_value(rows,'sensor.chauffe_eau_puissance',0,10000),
            'valve_open':op,'valve_close':cl,
            'valve_command': 'conflict' if op==cl==1 else ('open' if op==1 and cl==0 else 'close' if cl==1 and op==0 else 'idle' if op==cl==0 else 'unknown'),
            'mix_proxy':mix,'target_departure':val(rows,'sensor.zone_c_target_temp',0,110),
            'diematic_departure':val(rows,'sensor.zone_c_departure_temp',0,110),
            'boiler_target':val(rows,'sensor.boiler_calculated_temp',0,120),
            'boiler_max':val(rows,'sensor.boiler_max_temp',0,120,3600),
            'boiler_max_last_known':cached_value(rows,'sensor.boiler_max_temp',0,120),
            'boiler_max_setting':cached_value(rows,'number.boiler_max_temp_set',0,120),
            'fuel_gauge_pct':cached_value(rows,'sensor.fioul_remplissage_cuve_corrige',0,100),
            'fuel_stock_estimated_l':cached_value(rows,'sensor.fioul_stock_physique_estime',0,1e6),
            'outdoor':val(rows,'sensor.ext_temp',-40,55,1800),
            'head_m':w('hauteur_manometrique',0,30),'rpm':w('vitesse_moteur',0,10000),
            'electric_pump_w':w('puissance_electrique',0,2000),
            'mode':w('mode_regulation_brut',0,255,float('inf')),'setpoint_pct':w('consigne_bus_relative',0,100,float('inf')),
            'wilo_static_ages_seconds':static_ages,'wilo_static_quality':'known_states_pending_heartbeat_corroboration',
            'fuel_l':val(rows,'sensor.fioul_suivi_fin_total',0,1e9,600),
            'rooms':rooms,'rooms_expected':len(profiles),
            'sun_elevation':thermal.bounded(sun.get("a",{}).get("elevation"),-90,90) if sun else None,
            'cloud_coverage':thermal.bounded(weather.get("a",{}).get("cloud_coverage"),0,100) if weather else None}


def summarize_cycle(points, wilo_initial=None):
    # points start at observed OFF->ON and finish at the next OFF->ON.
    start,end=points[0][0],points[-1][0]
    stop=next(t for t,s in points if s['burner']==0)
    off=[(t,s['boiler']) for t,s in points if t>=stop and s['boiler'] is not None]
    peak_t,peak=max(off,key=lambda p:p[1]) if off else (None,None)
    # Peak is a sampled observation, not the actual instant of maximum.
    stop_temp=next(s['boiler'] for t,s in points if t==stop)
    phase={k:{'seconds':0.,'valid_seconds':0.,'positive_kwh':0.,'signed_kwh':0.,'fuel_l_observed':0.,'fuel_seconds':0.} for k in ('burner_on','post_cut_rise','off_cooling','off_unknown','restart_boundary')}
    valve=collections.Counter(); stages=collections.Counter(); ecs=set(); electric=set(); room_changes=0; action_changes=0
    weighted=collections.defaultdict(float); secs=collections.Counter(); fuel_reset=0
    wilo_regime=wilo_observation.cycle_context([sample for _,sample in points],wilo_initial)
    for (t,a),(u,b) in zip(points,points[1:]):
        gap=u-t
        k='burner_on' if t<stop else 'off_unknown' if peak_t is None else 'post_cut_rise' if t<peak_t else 'off_cooling'
        z=phase[k]; z['seconds']+=gap
        # Attribute to previous sampled state; transitions are uncertain by one sample.
        valve[a['valve_command']]+=gap
        stages[str(a['stage1'])+str(a['stage2'])]+=gap
        ecs.update((a['ecs'],b['ecs'])); electric.update((a['electric'],b['electric']))
        if a['kw'] is not None and b['kw'] is not None:
            z['valid_seconds']+=gap; z['positive_kwh']+=max(a['kw'],0)*gap/3600; z['signed_kwh']+=a['kw']*gap/3600
        if a['fuel_l'] is not None and b['fuel_l'] is not None:
            diff=fuel_delta(a['fuel_l'],b['fuel_l'],gap)
            if diff is not None:
                z['fuel_l_observed']+=diff; z['fuel_seconds']+=gap
            else: fuel_reset+=1
        for key in ('flow','delta','rpm','head_m','electric_pump_w','mix_proxy','outdoor','target_departure','supply','return'):
            if a[key] is not None and b[key] is not None:
                weighted[key]+=a[key]*gap; secs[key]+=gap
        for room in a['rooms'].keys() & b['rooms'].keys():
            room_changes+=abs(a['rooms'][room]['target']-b['rooms'][room]['target'])>.01
            action_changes+=a['rooms'][room]['action']!=b['rooms'][room]['action']
        if wilo_regime:
            rooms=a['rooms'].values()
            weighted['comfort_deficit_c']+=sum(max(0,room['target']-room['temp']) for room in rooms)*gap/len(rooms)
            secs['comfort_deficit_c']+=gap
    total=end-start; valid=sum(z['valid_seconds'] for z in phase.values()); fuel_sec=sum(z['fuel_seconds'] for z in phase.values())
    # Restart is a boundary, not a fictitious interval of positive duration.
    phase['restart_boundary']['boiler_c']=points[-1][1]['boiler']
    context='heating_only' if ecs=={0} else 'ecs_active' if ecs=={1} else 'unknown' if None in ecs else 'mixed'
    on_context={s['ecs'] for t,s in points if t<stop}
    electric_w=[s['electric_w'] for _,s in points]
    electric_context='active' if 1 in electric or any(v is not None and v>=1000 for v in electric_w) else 'off' if electric=={0} or all(v is not None and v<100 for v in electric_w) else 'unknown'
    return {'start':start,'stop':stop,'next_start':end,'duration_s':total,'on_s':stop-start,'off_s':end-stop,
            'boiler_start_c':points[0][1]['boiler'],'boiler_stop_c':stop_temp,'boiler_peak_c':peak,
            'peak_after_stop_s':peak_t-stop if peak_t is not None else None,
            'post_cut_rise_c':peak-stop_temp if peak is not None and stop_temp is not None else None,
            'boiler_next_start_c':points[-1][1]['boiler'],'peak_complete':len(off)==sum(t>=stop for t,_ in points),
            'context':context,'ecs_on_context':'no_ecs' if on_context=={0} else 'ecs' if on_context=={1} else 'mixed_or_unknown',
            'electric_ecs_context':electric_context,'phase':phase,'valve_command_seconds':dict(valve),'stage_command_seconds':dict(stages),
            'room_target_changes':room_changes,'room_action_changes':action_changes,
            'room_target_events':[{'t':u,'room':eid,'from':a['rooms'][eid]['target'],'to':b['rooms'][eid]['target']} for (t,a),(u,b) in zip(points,points[1:]) for eid in sorted(a['rooms'].keys() & b['rooms'].keys()) if abs(a['rooms'][eid]['target']-b['rooms'][eid]['target'])>.01][:100],
            'wilo_settings_changed':len({(s['mode'],s['setpoint_pct']) for _,s in points})>1,
            'wilo_observation':wilo_regime,
            'trace':[{'t':t,**{k:s[k] for k in ('stage1','stage2','boiler','supply','return','delta','flow','kw','valve_command','rpm','head_m','mode','setpoint_pct','target_departure','ecs','pump','mix_proxy')}} for t,s in points[:120]],'trace_truncated':len(points)>120,'observed_means':{k:weighted[k]/secs[k] for k in secs},
            'mean_coverage_seconds':dict(secs),'heat_coverage':valid/total,'positive_kwh_observed':sum(z['positive_kwh'] for z in phase.values()) if valid else None,
            'signed_kwh_observed':sum(z['signed_kwh'] for z in phase.values()) if valid else None,'fuel_coverage':fuel_sec/total,
            'fuel_l_observed':sum(z['fuel_l_observed'] for z in phase.values()) if fuel_sec else None,'fuel_counter_discontinuities':fuel_reset}


class Tracker:
    def __init__(self, saved=None):
        self.cycles=list(saved.get('cycles',[]))[-MAX_CYCLES:] if saved else []
        self.totals=dict(saved.get('totals',{})) if saved else {}
        for k in ('positive_kwh','signed_kwh','valid_seconds','observed_seconds','complete_cycles','discarded_cycles'):
            self.totals.setdefault(k,0.)
        self.prev=None; self.points=[]; self.life=None; self.life_changed=None
        self.wilo_previous=collections.deque(maxlen=24);self.wilo_initial=None
        self.balance_window=collections.deque((saved.get('balance_window',[]) if saved else [])[-3000:])
        self.memory=None; self.instant=None; self.boot=None; self.last_seen=saved.get('last_seen') if saved else None; self.window=collections.deque((saved.get('window',[]) if saved else [])[-3000:])
    def reset(self):
        if self.points:self.totals['discarded_cycles']+=1
        self.prev=None; self.points=[]; self.life=None; self.life_changed=None; self.memory=None; self.instant=None
        self.wilo_previous.clear();self.wilo_initial=None
    def observe(self,t,rows,profiles,boot):
        if self.boot!=boot or (self.prev and not 0<t-self.prev[0]<=MAX_GAP):self.reset()
        self.boot=boot
        if self.last_seen is not None and t<=self.last_seen:
            self.reset(); self.instant=sample(rows,profiles);self.instant.update(kw=None,heartbeat_confirmed=False,power_blockers=['non_monotonic_timestamp']);return self.instant
        self.last_seen=t
        s=sample(rows,profiles)
        if s['life'] is None:
            self.life=self.life_changed=None
        elif self.life is not None and s['life']!=self.life:
            self.life_changed=t
        self.life=s['life']
        s['heartbeat_confirmed']=self.life_changed is not None and 0<=t-self.life_changed<=240
        s['kw']=1.163*s['flow']*s['delta'] if s['raw_valid'] and s['heartbeat_confirmed'] else None
        s['power_calibrated']=False
        s['wilo_static_quality']='corroborated_not_individually_confirmed' if s['heartbeat_confirmed'] else 'unconfirmed'
        if not s['heartbeat_confirmed']:s['mode']=s['setpoint_pct']=None
        s['power_blockers']=[k for k,ok in (('flow',s['flow'] is not None),('shelly_delta',s['delta'] is not None and -40<=s['delta']<=50),('wilo_heartbeat',s['heartbeat_confirmed']),('wilo_errors',s['err']==0),('wilo_fault',s['fault']==0)) if not ok]
        if s['kw'] is None or s['pump']!=1 or s['flow']<=0:s['mix_proxy']=None
        if s['kw'] is None: self.memory=None
        if self.prev:
            pt,p=self.prev; gap=t-pt; self.totals['observed_seconds']+=gap
            if s['kw'] is not None and p['kw'] is not None:
                kwh=p['kw']*gap/3600
                self.totals['signed_kwh']+=kwh; self.totals['positive_kwh']+=max(0,kwh);self.totals['valid_seconds']+=gap
                self.window.append((pt,t,p['delta'],p['kw'],p['pump'],p['ecs']))
                fuel=fuel_delta(p['fuel_l'],s['fuel_l'],gap)
                if fuel is not None and p['pump']==s['pump']==1 and p['ecs']==s['ecs']==0:
                    self.balance_window.append((pt,t,kwh,fuel,p['boiler'],s['boiler']))
                if self.memory is None: self.memory=[0.]*len(TAUS)
                self.memory=[m*math.exp(-gap/(60*tau))+max(0,p['kw'])*(1-math.exp(-gap/(60*tau))) for m,tau in zip(self.memory,TAUS)]
            if p['burner'] is None or s['burner'] is None:
                if self.points:self.totals['discarded_cycles']+=1
                self.points=[]
            elif p['burner']==0 and s['burner']==1:
                if self.points:
                    self.points.append((t,s)); self.cycles.append(summarize_cycle(self.points,self.wilo_initial)); self.cycles=self.cycles[-MAX_CYCLES:];self.totals['complete_cycles']+=1
                    if len(self.cycles)>20:self.cycles[-21].pop('trace',None)
                self.points=[(t,s)]
                self.wilo_initial=wilo_observation.initial_room_state(t,s,self.wilo_previous)
            elif self.points:
                self.points.append((t,s))
                if t-self.points[0][0]>21600:
                    self.points=[]; self.totals['discarded_cycles']+=1
        self.prev=t,s; self.instant=s
        self.wilo_previous.append((t,s))
        while self.window and self.window[0][1]<t-86400:self.window.popleft()
        while self.balance_window and self.balance_window[0][1]<t-86400:self.balance_window.popleft()
        return s
    def state(self):return {'cycles':self.cycles,'totals':self.totals,'window':list(self.window),'balance_window':list(self.balance_window),'last_seen':self.last_seen}
    def report(self,now):
        windows={}
        for h in (1,24):
            intervals=[(max(0,b-max(a,now-h*3600)),d,k) for a,b,d,k,p,e in self.window if p==1 and e==0 and b>now-h*3600]
            sec=sum(a for a,_,_ in intervals)
            windows[str(h)]={'valid_minutes':sec/60,'mean_delta_c':sum(a*d for a,d,_ in intervals)/sec if sec else None,'mean_signed_kw':sum(a*k for a,_,k in intervals)/sec if sec else None}
        recent=[c for c in self.cycles if now-86400<=c['next_start']<=now]
        grouped={}
        for k in ('heating_only','ecs_active','mixed','unknown'):
            c=[x for x in recent if x['context']==k]
            grouped[k]={'count':len(c),'mean_on_min':sum(x['on_s'] for x in c)/60/len(c) if c else None,'mean_off_min':sum(x['off_s'] for x in c)/60/len(c) if c else None,'mean_period_min':sum(x['duration_s'] for x in c)/60/len(c) if c else None,'short_on_le_4min':sum(x['on_s']<=240+SHORT_CYCLE_JITTER_S for x in c)}
        return {'control':False,'causal':False,'status':'observation','instant':{k:v for k,v in (self.instant or {}).items() if k!='rooms'},'cycles_24h':grouped,'recent_cycles':[{k:v for k,v in c.items() if k not in ('trace','wilo_observation')} for c in recent[-5:]],'latest_cycle_trace':recent[-1].get('trace',[]) if recent else [], 'totals_since_activation':self.totals.copy(),'energy_coverage_observed':self.totals['valid_seconds']/self.totals['observed_seconds'] if self.totals['observed_seconds'] else None,'hydraulic_windows_hours':windows,'energy_validation':{'status':'uncalibrated','usable_for_efficiency':False,'usable_for_optimization':False,'fuel_source':'burner runtime estimate, not meter','heat_source':'Wilo estimated flow and contact probes','pci_reference_kwh_l':FUEL_PCI_KWH_L,'screen_kwh_l':BALANCE_ALERT_KWH_L,'paired_windows':{str(h):paired_balance(self.balance_window,now,h) for h in (1,6,24)},'limitations':'Only matching valid intervals, primary DHW off, circuit pump on; boundary temperature and coverage checks are screening, not an efficiency measurement. No correction applied.'},'short_cycle_jitter_seconds':SHORT_CYCLE_JITTER_S,'windows_scope':'observed intervals since activation; gaps excluded; checkpoint every five minutes','active_cycle_start':self.points[0][0] if self.points else None,'limitations':'Estimated flow; sampled command edges, not flame; no valve position or measured room heat; gap or reboot interrupts a cycle. Signed and positive energies are separate estimates.',
                'wilo_comparison':wilo_observation.comparisons(self.cycles)}


class Candidate:
    """Independent prequential 30-minute model. Learn the usefulness of several
    decaying past heat proxies rather than asserting a fixed radiator decay time.
    No future measured input, no automatic control, paired scoring only.
    """
    def __init__(self,saved=None):
        self.rooms=saved or {};self.pending={};self.last=None;self.room_memory={};self.room_prev={};self.residual_pending={};self.residual_previous={}
    def reset(self):self.pending.clear();self.last=None;self.room_memory.clear();self.room_prev.clear();self.residual_pending.clear();self.residual_previous.clear()
    def observe(self,t,rows,profiles,base,s,reference):
        gap=t-self.last if self.last is not None else 0
        if not 0<gap<=MAX_GAP:self.reset()
        self.last=t
        if s['kw'] is None or s['pump'] is None or s['ecs'] is None or s['mode'] is None or s['setpoint_pct'] is None:
            self.reset();return {}
        # Whole circuit power is not distributed by measured flow per room.
        # Normalize the demand-weighted proxy by all declared emitters; shares
        # cannot sum above one. Unmapped load is unknown; no actual room watts.
        f=thermal.thermal_features(rows,base,profiles)
        declared_emitters=sum(max(0,p.get('manual_emitters',0))+max(0,p.get('controlled_emitters',1)) for p in profiles.values())
        out={}
        for eid in set(self.pending)|set(self.room_memory):
            if eid not in f or eid not in s['rooms']:
                self.pending.pop(eid,None);self.room_memory.pop(eid,None);self.room_prev.pop(eid,None);self.residual_pending.pop(eid,None);self.residual_previous.pop(eid,None)
        for eid,(temp,target,x,sig) in f.items():
            r=s['rooms'].get(eid)
            if not r:continue
            p=profiles[eid]; demand=p.get('manual_emitters',0)+p.get('controlled_emitters',1)*int(r['action']=='heating')
            proxy=max(0,s['kw'])/60*demand/max(1,declared_emitters) if s['pump']==1 else 0.
            previous=self.room_prev.get(eid)
            memory=self.room_memory.get(eid,[0.]*len(TAUS))
            if previous is not None and 0<gap<=MAX_GAP:
                memory=[m*math.exp(-gap/(60*tau))+previous*(1-math.exp(-gap/(60*tau))) for m,tau in zip(memory,TAUS)]
            self.room_prev[eid]=proxy;self.room_memory[eid]=memory
            # Extra predictors: heat availability gated by demand and continuous
            # residual heat memories; flow and delta are circuit-wide proxies.
            vec=x+[proxy]+memory+[s['flow']/5, s['delta']/20]
            signature='hydraulic-v1:'+sig
            m=self.rooms.get(eid)
            if not m or m.get('signature')!=signature:
                m=self.rooms[eid]={'signature':signature,'w':[0.]*len(vec),'n':0,'ae':0.,'baseline_ae':0.,'paired_n':0,'paired_ae':0.,'reference_ae':0.}
                self.pending.pop(eid,None);self.residual_pending.pop(eid,None);self.residual_previous.pop(eid,None)
            context=(s['mode'],s['setpoint_pct'],rows.get('sensor.zone_c_heating_slope',{}).get('s'),rows.get('sensor.trial_valve_band',{}).get('s'),rows.get('sensor.boiler_max_temp',{}).get('s'),rows.get('number.hot_water_temp_day',{}).get('s'),rows.get('number.hot_water_temp_night',{}).get('s'))
            q=self.pending.get(eid)
            if q and (abs(target-q['target'])>.01 or q['context']!=context or abs(temp-q['last'])>1.5):self.pending.pop(eid,None);q=None
            if q:
                q['last']=temp
                if t-q['t']>=1800:
                    self.pending.pop(eid,None)
                    if t-q['t']<=1800+MAX_GAP and abs(temp-q['temp'])<=3:
                        err=temp-q['temp']-q['pred'];m['n']+=1;m['ae']+=abs(err);m['baseline_ae']+=abs(temp-q['temp'])
                        if q['ref'] is not None:
                            m['paired_n']+=1;m['paired_ae']+=abs(err);m['reference_ae']+=abs(temp-q['ref'])
                        norm=.1+sum(v*v for v in q['x']);m['w']=[max(-3,min(3,w+.15*err*v/norm)) for w,v in zip(m['w'],q['x'])]
                    q=None
            pred=max(-3,min(3,sum(w*v for w,v in zip(m['w'],vec))))
            if not q:self.pending[eid]={'t':t,'temp':temp,'target':target,'x':vec,'pred':pred,'last':temp,'context':context,'ref':num(reference.get(eid,{}).get('prediction_30min'))}
            residual=self.observe_residual(eid,t,rows,p,s,r,m,context)
            n,pn=m['n'],m['paired_n']
            out[eid]={'prediction_30min':round(temp+pred,3),'samples':n,'mae':m['ae']/n if n else None,'baseline_mae':m['baseline_ae']/n if n else None,'paired_samples':pn,'paired_mae':m['paired_ae']/pn if pn else None,'paired_reference_mae':m['reference_ae']/pn if pn else None,'heat_availability_proxy':proxy,'residual_weights':dict(zip(map(str,TAUS),m['w'][12:16])),'observed_residual':residual,'validated':False}
        return out

    def observe_residual(self,eid,t,rows,p,s,r,m,context):
        """Empirical, night-only room response after heating demand ceases.
        Full 60-minute windows only; interruptions are censored, not zero decay.
        This is effective room response, not radiator or building time constant.
        """
        stats=m.setdefault('residual',{'n':0,'rise_sum':0.,'peak_delay_sum':0.,'end_change_sum':0.})
        elev=thermal.solar_context(rows).get('elevation')
        ac_ok=all(fresh(rows,e,1800) and (rows[e].get('s')=='off' or rows[e].get('a',{}).get('hvac_action')=='idle') for e in p.get('air_conditioners',[]))
        eligible=elev is not None and elev<=0 and ac_ok and s['ecs']==0 and p.get('manual_emitters',0)==0
        old=self.residual_previous.get(eid); pending=self.residual_pending.get(eid)
        if not eligible or r['action']=='heating':
            self.residual_pending.pop(eid,None)
        elif pending:
            if abs(r['target']-pending['target'])>.01 or context!=pending['context'] or abs(r['temp']-pending['last'])>1.5:
                self.residual_pending.pop(eid,None)
            else:
                pending['last']=r['temp']
                if r['temp']>pending['peak']+.005:pending['peak']=r['temp'];pending['peak_t']=t
                if t-pending['t']>=3600:
                    if t-pending['t']<=3600+MAX_GAP and abs(r['temp']-pending['temp'])<=3:
                        stats['n']+=1;stats['rise_sum']+=pending['peak']-pending['temp'];stats['peak_delay_sum']+=(pending['peak_t']-pending['t'])/60;stats['end_change_sum']+=r['temp']-pending['temp']
                    self.residual_pending.pop(eid,None)
        elif old and old['action']=='heating' and old['eligible'] and old['target']==r['target'] and old['context']==context:
            self.residual_pending[eid]={'t':t,'temp':r['temp'],'peak':r['temp'],'peak_t':t,'target':r['target'],'last':r['temp'],'context':context}
        self.residual_previous[eid]={'action':r['action'],'target':r['target'],'eligible':eligible,'context':context}
        n=stats['n']
        return {'windows':n,'mean_peak_rise_c':stats['rise_sum']/n if n else None,'mean_peak_delay_min':stats['peak_delay_sum']/n if n else None,'mean_change_60min_c':stats['end_change_sum']/n if n else None,'scope':'night, controlled emitters only, unchanged target, no DHW primary, AC inactive; observed room response, not physical decay constant'}


def read_state(path):
    try:
        o=json.loads(path.read_text())
        if o.get('schema')!=1 or not isinstance(o.get('tracker'),dict) or not isinstance(o.get('rooms'),dict):raise ValueError('schema')
        tr=o['tracker']
        if not isinstance(tr.get('cycles'),list) or not isinstance(tr.get('totals'),dict):raise ValueError('tracker')
        if any(num(v) is None for v in tr['totals'].values()):raise ValueError('totals')
        if tr.get('last_seen') is not None and num(tr['last_seen']) is None:raise ValueError('last_seen')
        if not isinstance(tr.get('window',[]),list) or any(not isinstance(v,(list,tuple)) or len(v)!=6 or any(num(x) is None for x in v[:4]) or v[1]<=v[0] for v in tr.get('window',[])):raise ValueError('window')
        for c in tr['cycles']:
            if not isinstance(c,dict) or any(num(c.get(k)) is None for k in ('next_start','on_s','off_s','duration_s')) or c.get('context') not in ('heating_only','ecs_active','mixed','unknown'):raise ValueError('cycle')
        if 'seeded_rooms' in o and not isinstance(o['seeded_rooms'],dict):raise ValueError('seeded rooms')
        for m in list(o['rooms'].values())+list(o.get('seeded_rooms',{}).values()):
            if not isinstance(m.get('signature'),str) or len(m['w'])!=18 or any(num(v) is None or abs(v)>3 for v in m['w']):raise ValueError('weights')
            if 'residual' in m and (not isinstance(m['residual'],dict) or any(num(m['residual'].get(k)) is None for k in ('n','rise_sum','peak_delay_sum','end_change_sum'))):raise ValueError('residual')
            for k in ('n','ae','baseline_ae','paired_n','paired_ae','reference_ae'):
                if num(m.get(k)) is None or m[k]<0:raise ValueError('scores')
        return o,None
    except FileNotFoundError:return {},None
    except (OSError,ValueError,TypeError,KeyError,AttributeError):return {},'hydraulic_archive_unreadable'


def replay(root, profiles, cutoff, feature_fn, write, days=14, budget=128*1024**2, limit=20000):
    """Archive-only strict replay, separate from live totals and existing models.
    Deduplicate equal timestamps; never bridge boots, gaps or overlaps.
    """
    tracker=Tracker(); model=Candidate(); comparator=thermal.Shadow(); closed=int(cutoff//3600)*3600
    report={'status':'running','control':False,'files':0,'errors':0,'samples':0,'duplicates':0,'budget_limited':False,'valid_heat_samples':0,'scope':'closed local archives only, strict freshness, separate from live totals'}
    groups={}
    for p in sorted(root.glob('obs-*.jsonl.gz'),reverse=True):
        try:
            h=dt.datetime.strptime(p.name[4:15],'%Y%m%d-%H').replace(tzinfo=dt.timezone.utc).timestamp()
            if not closed-days*86400<=h<closed:continue
            size=p.stat().st_size
            if size>budget:report['budget_limited']=True;break
            budget-=size;groups.setdefault(h,[]).append(p)
        except (ValueError,OSError):report['errors']+=1
    last=None; last_boot=None; predictions={}
    for h,paths in sorted(groups.items()):
        batch=[]
        for p in paths:
            try:
                with gzip.open(p,'rt',encoding='utf-8') as f:
                    for line in f:
                        row=json.loads(line); t=num(row.get('ts'))
                        if t is not None and h<=t<h+3600 and isinstance(row.get('entities'),dict) and isinstance(row.get('boot'),str):batch.append((t,row['boot'],row['entities']))
                report['files']+=1
            except (OSError,EOFError,ValueError,UnicodeError):report['errors']+=1
        ordered=sorted(batch,key=lambda z:(z[0],z[1]))
        counts=collections.Counter(t for t,_,_ in ordered)
        for t,boot,rows in ordered:
            if counts[t]>1:
                report['duplicates']+=1;tracker.reset();model.reset();comparator.reset_pending();continue
            if last is not None and t<=last:report['duplicates']+=1;continue
            if report['samples']>=limit:report['budget_limited']=True;break
            if boot!=last_boot or last is None or t-last>MAX_GAP:model.reset();comparator.reset_pending()
            s=tracker.observe(t,rows,profiles,boot); base=feature_fn(rows)
            ref=comparator.observe(t,rows,base,profiles,{})
            predictions=model.observe(t,rows,profiles,base,s,ref)
            report['samples']+=1;report['valid_heat_samples']+=s['kw'] is not None;last=t;last_boot=boot
        if report['samples']>=limit:break
        time.sleep(.02)
    report['status']='partial' if report['errors'] or report['budget_limited'] else 'complete'
    report['complete_cycles']=tracker.totals['complete_cycles'];report['model_evaluations']=sum(m['n'] for m in model.rooms.values())
    report['wilo_comparison']=wilo_observation.comparisons(tracker.cycles)
    report['scores']={eid:{'samples':m['n'],'mae':m['ae']/m['n'] if m['n'] else None,'paired_samples':m['paired_n'],'paired_mae':m['paired_ae']/m['paired_n'] if m['paired_n'] else None,'paired_reference_mae':m['reference_ae']/m['paired_n'] if m['paired_n'] else None} for eid,m in model.rooms.items()}
    write(root/'hydraulic_replay.json',{'schema':1,'report':report,'tracker':tracker.state(),'rooms':model.rooms})
    return report
