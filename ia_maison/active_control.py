"""Bounded closed-loop circuit C controller. Explicit opt-in; no Wilo/ECS writes.
Only the existing HA number service is used. Physical readback is not proven by HTTP.
"""
import collections, datetime, gzip, json, math, os, uuid
import hydraulic
import inertia
from pathlib import Path
from urllib import request
from zoneinfo import ZoneInfo
from supervised_transport import SupervisedTransport, _safe_opener

DAY='number.zone_c_temp_day'
MODE='select.zone_c_mode'
ROOMS=('climate.entree','climate.cuisine_2','climate.sejour','climate.salon_tv',
       'climate.buanderie','climate.bureau','climate.chambre_monique','climate.chambre_invite',
       'climate.chambre_adaline','climate.chambre_octave','climate.sdb_valeric','climate.chambre_radiateurs_eve')
BASE=23.0
LOW=22.5
HIGH=23.5
EXCURSIONS=(LOW,HIGH)
MAX_TRIAL=3600
DWELL=1800
PARIS=ZoneInfo('Europe/Paris')

def num(x):
    try:
        v=float(x)
        return v if not isinstance(x,bool) and math.isfinite(v) else None
    except (TypeError,ValueError,OverflowError):return None

def current(rows,e,age=420):
    r=rows.get(e,{})
    a=num(r.get('age'))
    return r if r.get('q')=='ok' and a is not None and -5<=a<=age else {}

def metrics(rows):
    data={}
    for e in ROOMS:
        r=current(rows,e,3600);a=r.get('a',{});t=num(a.get('current_temperature'));g=num(a.get('temperature'))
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
    if not metrics(rows):return 'mesures_pieces_indisponibles'
    return None

def trajectory(history, room, goal, now, max_gap):
    window = []
    end = now
    for stamp, readings in reversed(history):
        if not 0 <= end - stamp <= max_gap:
            break
        reading = readings.get(room)
        if reading is None or reading['goal'] != goal:
            break
        window.append((stamp, reading))
        if now - stamp >= 900:
            return window
        end = stamp
    return []


def decision(rows, history, now, *, hydraulics=None, forecasts=None,
             room_inertia=None, max_gap=150, allow_boost=False):
    rooms = metrics(rows)
    def result(reason, target=BASE, **details):
        return {'reason': reason, 'target': target, 'rooms': rooms, **details}

    bad = conditions(rows, now)
    if bad:
        return result(bad)
    weather = inertia.weather(rows, now, now + 1800)
    outdoor = num(rows.get('sensor.ext_temp', {}).get('s'))
    cold = []
    sustained = []
    comfortable = []
    for eid, room in rooms.items():
        window = trajectory(history, eid, room['goal'], now, max_gap)
        if not window:
            continue
        stamp, old = window[-1]
        trend = (room['temperature'] - old['temperature']) * 1800 / (now - stamp)
        projection = room['temperature'] + max(-1, min(1, trend))
        prediction = (forecasts or {}).get(eid, {})
        learned = num(prediction.get('prediction_30min'))
        mae = num(prediction.get('mae'))
        baseline = num(prediction.get('baseline_mae'))
        if (learned is not None and mae is not None and baseline is not None
                and prediction.get('samples', 0) >= 20 and mae < min(.4, baseline)):
            projection = (projection + learned) / 2
        loss = num((room_inertia or {}).get(eid, {}).get('cooling_coefficient_per_hour'))
        if weather and outdoor is not None and loss is not None and 0 < loss <= .5:
            projection += max(-.4, min(.4, .5 * loss * (weather['temp'] - outdoor)))
        goal, _ = inertia.target(rows, eid, now + 1800)
        goal = room['goal'] if goal is None else goal
        room['projection_30min'] = round(projection, 2)
        room['future_goal'] = goal
        if room['gap'] > .35 or projection < goal - .3:
            cold.append(eid)
            if (room['action'] == 'heating' and
                    all(r['action'] == 'heating' for _, r in window)
                    and (all(r['gap'] > .35 for _, r in window) or goal > room['goal'])
                    and (projection < goal - .3 or room['gap'] > .7)):
                sustained.append(eid)
        elif (room['gap'] <= .1 and projection >= goal
              and room['action'] in ('idle', 'off', 'heating')):
            comfortable.append(eid)

    circuit = hydraulics or {}
    confirmed = circuit.get('heartbeat_confirmed') is True
    flow = num(circuit.get('flow'))
    power = num(circuit.get('kw'))
    departure = num(current(rows, 'sensor.zone_c_departure_temp', 120).get('s'))
    water_goal = num(current(rows, 'sensor.zone_c_target_temp', 120).get('s'))
    if cold:
        if confirmed and (flow is not None and flow <= .15 or
                          circuit.get('fault') not in (0, None) or
                          circuit.get('err') not in (0, None)):
            return result('distribution_hydraulique_suspecte', cold_rooms=cold)
        if (len(sustained) >= 2 and confirmed and power is not None and power > .5
                and water_goal is not None and 25 <= water_goal <= 57
                and departure <= 55 and abs(departure - water_goal) <= 3
                and circuit.get('valve_command') not in ('conflict', 'unknown', None)):
            if not allow_boost:
                return result('plafond_hausse_non_autorise', cold_rooms=cold)
            return result('deficit_reparti_depart_suit_consigne', HIGH, cold_rooms=cold)
        if len(cold) == 1 and confirmed and power is not None and power > .5:
            return result('deficit_local_circuit_alimente', cold_rooms=cold)
        return result('besoin_thermique', cold_rooms=cold)
    if len(comfortable) == len(ROOMS):
        return result('marge_confort_sur_ensemble_maison', LOW)
    return result('marge_insuffisante')

class Backend:
    def __init__(self,token,read,opener=None):
        self.token=token;self.read=read;self.open=opener or _safe_opener()
        self.guard=SupervisedTransport(token)
    def snapshot(self):
        raw,rows=self.read();by={r['entity_id']:r for r in raw};r=by.get(DAY,{})
        return {'target':num(r.get('state')),'rev':r.get('last_changed'),
                'mode':by.get(MODE,{}).get('state'),'rows':rows}
    def clear(self):return self.guard.old_regulator_stopped()
    def write(self,target):
        if target not in (BASE,*EXCURSIONS):raise ValueError('target outside whitelist')
        q=request.Request('http://supervisor/core/api/services/number/set_value',
            data=json.dumps({'entity_id':DAY,'value':target}).encode(),method='POST',
            headers={'Authorization':'Bearer '+self.token,'Content-Type':'application/json'})
        with self.open(q,timeout=8) as r:
            if r.geturl()!=q.full_url or r.getcode()!=200:raise OSError('unknown dispatch')
        # HTTP acknowledgement alone never counts as confirmed.

class Controller:
    def __init__(self,path,backend,enabled=False,poll_seconds=60,allow_boost=False):
        self.path=Path(path);self.backend=backend;self.enabled=enabled is True
        self.allow_boost=allow_boost is True
        self.boot=uuid.uuid4().hex
        self.max_gap=max(150,poll_seconds+30)
        self.history=collections.deque(maxlen=150);self.last=None;self.error=None;self.last_result={}
        try:
            self.state=json.loads(self.path.read_text())
            if self.state.get('schema')!=1 or self.state.get('phase') not in ('idle','pending','active','blocked'):raise ValueError()
            if self.state['phase'] in ('pending','active') and (num(self.state.get('deadline')) is None or num(self.state.get('last_attempt')) is None):raise ValueError()
            if self.state['phase']=='pending' and self.state.get('wanted') not in (BASE,*EXCURSIONS):raise ValueError()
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
                if tail and stamp-tail[-1][0]>self.max_gap:tail=[]
                tail.append((stamp,point))
            self.history.extend(tail);self.last=max(points)
    def view(self):return {'enabled':self.enabled,'state':self.state,'decision':self.last_result,'error':self.error,'scope':DAY,'wilo_write':False,'ecs_write':False,'room_write':False}
    def step(self,rows,now,**context):
        if self.last is not None and (now<=self.last or now-self.last>self.max_gap):self.history.clear();self.boot=uuid.uuid4().hex
        self.last=now;self.history.append((now,metrics(rows)))
        context.update(max_gap=self.max_gap, allow_boost=self.allow_boost)
        d=decision(rows,self.history,now,**context);self.last_result=d
        if not self.enabled:return self.view()
        try:
            self.error=None
            self._step(d,now,context)
        except Exception as e:
            self.error=type(e).__name__
            # A pending record is written before every POST. Never replay it blindly.
        return self.view()
    def _step(self,d,now,context):
        phase=self.state['phase']
        if phase=='blocked':return
        s=self.backend.snapshot();target=s['target'];rev=s['rev']
        if phase=='pending':
            if self.state.get('dispatch_ack') is True and target==self.state['wanted'] and rev and rev!=self.state['before_rev']:
                if target in EXCURSIONS:self.persist(phase='active',owned_target=target,owned_rev=rev,reason='consigne_ha_relue')
                else:self.persist(phase='idle',reason='retour_ha_relu',owned_rev=None)
            elif now-self.state['last_attempt']>180:self.persist(phase='blocked',reason='envoi_non_confirme_verifier_reglage')
            return
        if phase=='active' and (target!=self.state.get('owned_target',LOW) or rev!=self.state.get('owned_rev')):
            self.persist(phase='blocked',reason='intervention_externe_ne_pas_ecraser');return
        if not self.backend.clear():self.last_result['blocked']='ancien_regulateur_non_confirme_arrete';return
        if s['mode']!='AUTO' or not rev:self.last_result['blocked']='mode_circuit_non_confirme';return
        if phase == 'active':
            if d['target'] == target and now < self.state['deadline']:
                return
            wanted = BASE
        else:
            if target != BASE:
                self.last_result['blocked'] = 'consigne_manuelle_preservee'
                return
            last = self.state.get('last_outcome') or {}
            dwell = 2 * DWELL if last.get('target') == d['target'] and last.get('poor_response') else DWELL
            if now - self.state.get('last_attempt', 0) < dwell:
                return
            wanted = d['target']
            if wanted == BASE:
                return
        verify = self.backend.snapshot()
        if (verify['target'], verify['rev'], verify['mode']) != (target, rev, 'AUTO'):
            return
        # Even a restore waits for confirmed primary DHW idle.
        rows = verify['rows']
        if (current(rows, 'sensor.diematic_read_confirmation', 120).get('proof_status') != 'live'
                or current(rows, 'binary_sensor.hot_water_pump', 120).get('s') != 'off'):
            return
        circuit = context.get('hydraulics') or {}
        latest = hydraulic.sample(rows, {})
        confirmed = circuit.get('heartbeat_confirmed') is True and latest['life'] is not None
        latest['heartbeat_confirmed'] = confirmed
        latest['kw'] = 1.163 * latest['flow'] * latest['delta'] if confirmed and latest['raw_valid'] else None
        if wanted != BASE and decision(rows, self.history, now,
                **{**context, 'hydraulics': latest})['target'] != wanted:
            return
        if not self.backend.clear():
            return
        changes = {}
        if wanted != BASE:
            watched = d.get('cold_rooms', d['rooms'])
            changes['before_rooms'] = {eid: (d['rooms'][eid]['temperature'], d['rooms'][eid]['goal'])
                                       for eid in watched}
            changes['fuel_start_l'] = latest['fuel_l']
            changes['trial_boot'] = self.boot
        elif self.state.get('before_rooms'):
            continuous = self.state.get('trial_boot') == self.boot and len(self.history) > 1
            elapsed = now - self.state['last_attempt']
            fuel = hydraulic.fuel_delta(self.state.get('fuel_start_l'), latest['fuel_l'], elapsed)
            comparable = [r['temperature'] - old[0] for eid, old in self.state['before_rooms'].items()
                          if (r := d['rooms'].get(eid)) and r['goal'] == old[1]]
            mean = sum(comparable) / len(comparable) if comparable and continuous else None
            changes['last_outcome'] = {
                'target': target,
                'elapsed_s': elapsed,
                'comparable_rooms': len(comparable),
                'mean_room_change_c': mean,
                'fuel_delta_l': fuel if continuous else None,
                'poor_response': mean is not None and
                    (target == HIGH and elapsed >= MAX_TRIAL and mean < .15 or target == LOW and mean < -.25),
                'end_reason': d['reason'],
            }
        self.persist(phase='pending', wanted=wanted, before_rev=rev, last_attempt=now,
                     deadline=now+MAX_TRIAL if wanted != BASE else self.state.get('deadline'),
                     reason=d['reason'], dispatch_ack=False, **changes)
        self.backend.write(wanted)
        self.persist(dispatch_ack=True)
