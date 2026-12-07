"""Bounded closed-loop circuit C controller. Explicit opt-in; no Wilo/ECS writes.
Only the existing HA number service is used. Physical readback is not proven by HTTP.
"""
import collections, datetime, gzip, json, math, os, time
from pathlib import Path
from urllib import request
from zoneinfo import ZoneInfo
from circuit_c import MIN_FLOW
from wilo_flow_proof import FLOW, FlowProofTracker
from supervised_transport import SupervisedTransport, _safe_opener

DAY='number.zone_c_temp_day'
MODE='select.zone_c_mode'
ROOMS=('climate.entree','climate.cuisine_2','climate.sejour','climate.salon_tv',
       'climate.buanderie','climate.bureau','climate.chambre_monique','climate.chambre_invite',
       'climate.chambre_adaline','climate.chambre_octave','climate.sdb_valeric','climate.chambre_radiateurs_eve')
BASE=23.0
LOW=22.5
MAX_TRIAL=3600
DWELL=1800
PARIS=ZoneInfo('Europe/Paris')

def num(x):
    try:
        v=float(x)
        return v if not isinstance(x,bool) and math.isfinite(v) else None
    except (TypeError,ValueError):return None

def current(rows,e,age=420):
    r=rows.get(e,{})
    a=num(r.get('age'))
    return r if r.get('q')=='ok' and a is not None and -5<=a<=age else {}

def metrics(rows):
    data={}
    for e in ROOMS:
        r=current(rows,e);a=r.get('a',{});t=num(a.get('current_temperature'));g=num(a.get('temperature'))
        if r.get('s') not in ('auto','heat') or None in (t,g) or not 10<=t<=30 or not 16<=g<=24:continue
        data[e]={'temperature':t,'goal':g,'gap':round(g-t,3),'action':a.get('hvac_action')}
    return data

def conditions(rows,now):
    proof=current(rows,'sensor.diematic_read_confirmation',120)
    if proof.get('proof_status')!='live':return 'lecture_diematic_non_confirmee'
    if current(rows,'binary_sensor.hot_water_pump',120).get('s')!='off':return 'priorite_ecs'
    if current(rows,'binary_sensor.zone_c_pump',120).get('s')!='on':return 'circulation_non_confirmee'
    d=num(current(rows,'sensor.zone_c_departure_temp',120).get('s'))
    if d is None or not 25<=d<=65:return 'depart_hors_limites'
    out=num(current(rows,'sensor.ext_temp',120).get('s'))
    if out is None or out<0:return 'gel_ou_meteo_non_confirmee'
    if current(rows,'select.meylan_house_mode').get('s')!='schedule' or current(rows,'sensor.meylan_house_state').get('s')!='at_home':return 'mode_maison_non_confirme'
    local=datetime.datetime.fromtimestamp(now,PARIS)
    if not 8<=local.hour<20:return 'hors_fenetre_jour'
    if len(metrics(rows))!=len(ROOMS):return 'mesures_pieces_incompletes'
    return None

def decision(rows,history,now):
    m=metrics(rows);bad=conditions(rows,now)
    if bad:return {'reason':bad,'target':BASE,'rooms':m}
    # Use temperature trajectory over a real continuous 15-35 min interval,
    # excluding schedule changes. Extrapolation is a conservative screening, not MPC.
    candidates=[(t,x) for t,x in history if 900<=now-t<=2100 and set(x)==set(m)]
    if not candidates:return {'reason':'historique_trajectoire_insuffisant','target':BASE,'rooms':m}
    t,old=candidates[-1];scale=1800/(now-t)
    window=[(stamp,values) for stamp,values in history if t<=stamp<=now]
    if any(b-a>150 for (a,_),(b,_) in zip(window,window[1:])) or any(set(values)!=set(m) or any(values[e]['goal']!=m[e]['goal'] for e in m) for _,values in window):
        return {'reason':'trajectoire_interrompue_ou_consigne_modifiee','target':BASE,'rooms':m}
    for e,r in m.items():
        if old[e]['goal']!=r['goal']:return {'reason':'changement_consigne_piece','target':BASE,'rooms':m}
        r['projection_30min']=round(r['temperature']+max(-1,min(1,(r['temperature']-old[e]['temperature'])*scale)),2)
    cold=[e for e,r in m.items() if r['gap']>.35 or r['projection_30min']<r['goal']-.3]
    if cold:return {'reason':'besoin_thermique','target':BASE,'rooms':m,'cold_rooms':cold}
    if all(r['gap']<=0.1 and r['projection_30min']>=r['goal'] for r in m.values()):
        return {'reason':'marge_confort_sur_ensemble_maison','target':LOW,'rooms':m}
    return {'reason':'marge_insuffisante','target':BASE,'rooms':m}

class Backend:
    def __init__(self,token,read,opener=None):
        self.token=token;self.read=read;self.open=opener or _safe_opener()
        self.guard=SupervisedTransport(token)
    def snapshot(self):
        raw,rows=self.read();by={r['entity_id']:r for r in raw};r=by.get(DAY,{})
        return {'target':num(r.get('state')),'rev':r.get('last_changed'),
                'mode':by.get(MODE,{}).get('state'),'rows':rows,'raw_rows':by}
    def clear(self):return self.guard.old_regulator_stopped()
    def write(self,target):
        if target not in (BASE,LOW):raise ValueError('target outside whitelist')
        q=request.Request('http://supervisor/core/api/services/number/set_value',
            data=json.dumps({'entity_id':DAY,'value':target}).encode(),method='POST',
            headers={'Authorization':'Bearer '+self.token,'Content-Type':'application/json'})
        with self.open(q,timeout=8) as r:
            if r.geturl()!=q.full_url or r.getcode()!=200:raise OSError('unknown dispatch')
        # HTTP acknowledgement alone never counts as confirmed.

class Controller:
    def __init__(self,path,backend,enabled=False,clock=None):
        self.path=Path(path);self.backend=backend;self.enabled=enabled is True
        self.flow_tracker=FlowProofTracker()
        self.flow_started=False
        self.clock=clock
        self.history=collections.deque(maxlen=150);self.last=None;self.error=None;self.last_result={}
        try:
            self.state=json.loads(self.path.read_text())
            if self.state.get('schema')!=1 or self.state.get('phase') not in ('idle','pending','active','blocked'):raise ValueError()
            if self.state['phase'] in ('pending','active') and (num(self.state.get('deadline')) is None or num(self.state.get('last_attempt')) is None):raise ValueError()
            if self.state['phase']=='pending' and self.state.get('wanted') not in (BASE,LOW):raise ValueError()
        except FileNotFoundError:self.state={'schema':1,'phase':'idle','last_attempt':0}
        except Exception:self.state={'schema':1,'phase':'blocked','reason':'journal_illisible'}
        # Preserve evidence across restart; do not extend an outstanding trial.
    def persist(self,**changes):
        new={**self.state,**changes};tmp=self.path.with_suffix('.tmp')
        with tmp.open('w') as f:json.dump(new,f,allow_nan=False);f.flush();os.fsync(f.fileno())
        os.replace(tmp,self.path);self.state=new
        fd=os.open(self.path.parent,os.O_RDONLY)
        try:os.fsync(fd)
        finally:os.close(fd)
    def seed(self,root,now):
        # Read only recent archive members; never mutate them. Ignore gaps and duplicate timestamps.
        points={}
        for p in sorted(Path(root).glob('obs-*.jsonl.gz'),key=lambda p:p.stat().st_mtime,reverse=True)[:5]:
            try:
                with gzip.open(p,'rt') as f:
                    for line in f:
                        j=json.loads(line);t=num(j.get('ts'))
                        if t is not None and now-3600<=t<now:points[t]=metrics(j['entities'])
            except (OSError,ValueError,KeyError,EOFError):continue
        if points:
            tail=[]
            for stamp,point in sorted(points.items()):
                if tail and stamp-tail[-1][0]>150:tail=[]
                tail.append((stamp,point))
            self.history.extend(tail);self.last=max(points)
    def view(self):return {'enabled':self.enabled,'state':self.state,'decision':self.last_result,'error':self.error,'scope':DAY,'wilo_write':False,'ecs_write':False,'room_write':False}
    def flow_ready(self,rows,raw_rows,now,*,qualify):
        # Qualify acquisitions only on the ordinary observation loop. Cached
        # service prechecks may veto a step, never manufacture its recovery.
        reading = num(raw_rows.get(FLOW,{}).get('state'))
        interrupted = (reading is None or reading<MIN_FLOW
                       or current(rows,'sensor.diematic_read_confirmation',120).get('proof_status')!='live'
                       or current(rows,'binary_sensor.zone_c_pump',120).get('s')!='on'
                       or current(rows,'binary_sensor.hot_water_pump',120).get('s')!='off')
        acquisition = self.flow_tracker.observe(raw_rows,now,interrupted=interrupted,qualify=qualify)
        return acquisition is not None and acquisition.value>=MIN_FLOW

    def step(self,rows,now,*,raw_rows=None):
        gap = self.last is not None and (now<=self.last or now-self.last>150)
        if gap:self.history.clear()
        self.last=now;self.history.append((now,metrics(rows)))
        d=decision(rows,list(self.history),now);self.last_result=d
        if not self.enabled:return self.view()
        try:
            if self.state['phase']!='idle':
                # Confirm or restore an existing command independently of the
                # producer, then acquire fresh evidence before any next trial.
                self.flow_started=False
                self._step(d,now,False)
                return self.view()
            observed_at=self.clock() if self.clock else now
            if not self.flow_started or gap:
                # Archives and retained MQTT state cannot establish that the
                # circuit recovered since a restart or missed observation.
                self.flow_tracker.interrupt(observed_at)
                self.flow_started=True
            ready=self.flow_ready(rows,raw_rows or {},observed_at,qualify=True)
            self._step(d,now,ready)
        except Exception as e:
            self.flow_tracker.interrupt(self.clock() if self.clock else now)
            self.error=type(e).__name__
            # A pending record is written before every POST. Never replay it blindly.
        return self.view()
    def _step(self,d,now,flow_ready):
        phase=self.state['phase']
        if phase=='blocked':return
        s=self.backend.snapshot();target=s['target'];rev=s['rev']
        if phase=='pending':
            if self.state.get('dispatch_ack') is True and target==self.state['wanted'] and rev and rev!=self.state['before_rev']:
                if target==LOW:self.persist(phase='active',owned_rev=rev,deadline=self.state['deadline'],reason='consigne_ha_relue')
                else:self.persist(phase='idle',reason='retour_ha_relu',owned_rev=None)
            elif now-self.state['last_attempt']>180:self.persist(phase='blocked',reason='envoi_non_confirme_verifier_reglage')
            return
        if phase=='active' and (target!=LOW or rev!=self.state.get('owned_rev')):
            self.persist(phase='blocked',reason='intervention_externe_ne_pas_ecraser');return
        read_at=self.clock() if self.clock else now
        if phase=='idle':
            snapshot_ready=self.flow_ready(s['rows'],s.get('raw_rows',{}),read_at,qualify=False)
            flow_ready=flow_ready and snapshot_ready
        if not self.backend.clear():self.last_result['blocked']='ancien_regulateur_non_confirme_arrete';return
        if s['mode']!='AUTO' or not rev:self.last_result['blocked']='mode_circuit_non_confirme';return
        if phase=='active':
            wanted=BASE if d['target']==BASE or now>=self.state['deadline'] else LOW
            if wanted==LOW:return
        else:
            if target!=BASE:self.last_result['blocked']='consigne_manuelle_preservee';return
            if now-self.state.get('last_attempt',0)<DWELL or d['target']!=LOW:return
            if not flow_ready:
                self.last_result['blocked']='debit_c_non_confirme'
                return
            # Re-evaluate the freshly read snapshot before reducing heat.
            if decision(s['rows'],list(self.history),read_at)['target']!=LOW:return
            wanted=LOW
        # Two independent cached reads; never write over a user change.
        verify=self.backend.snapshot()
        if (verify['target'],verify['rev'],verify['mode'])!=(target,rev,'AUTO'):return
        if wanted==LOW and decision(verify['rows'],list(self.history),now)['target']!=LOW:return
        if not self.backend.clear():return
        if wanted==LOW and not self.flow_ready(verify['rows'],verify.get('raw_rows',{}),
                                               self.clock() if self.clock else now,qualify=False):
            self.last_result['blocked']='debit_c_non_confirme'
            return
        self.persist(phase='pending',wanted=wanted,before_rev=rev,last_attempt=now,
                     deadline=now+MAX_TRIAL if wanted==LOW else self.state.get('deadline'),reason=d['reason'],dispatch_ack=False)
        self.backend.write(wanted)
        self.persist(dispatch_ack=True)
