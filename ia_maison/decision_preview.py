"""Read-only view for IA Maison's existing Ingress. No network, file writes or command API.
Consumes already collected and cleaned HA rows. No causal inference or prediction.
"""
import copy, json, math, threading, time
from collections import deque
from pathlib import Path

ROOMS = {'climate.cuisine_2':'Cuisine', 'climate.salon_tv':'Salon TV'}
WATCH = {'number.zone_c_temp_day':'Consigne virtuelle jour', 'number.zone_c_temp_night':'Consigne virtuelle nuit',
 'sensor.zone_c_heating_slope':'Pente Diematic', 'sensor.wilo_circuit_c_consigne_bus_relative':'Wilo : consigne bus (%)',
 'sensor.zone_c_mode':'Mode circuit C', 'sensor.chauffage_c_etat':'État régulateur C',
 'binary_sensor.hot_water_pump':'Pompe primaire ECS', 'switch.chauffe_eau':'Appoint électrique ECS'}
METRICS = {'sensor.ext_temp':'Extérieur', 'sensor.boiler_temp':'Chaudière', 'sensor.zone_c_target_temp':'Départ cible',
 'sensor.hot_water_temp':'ECS', 'sensor.wilo_circuit_c_debit_estime':'Débit Wilo estimé',
 'sensor.wilo_circuit_c_puissance_electrique':'Puissance Wilo', 'sensor.chauffe_eau_puissance':'Puissance ECS',
 'sensor.fioul_suivi_fin_total':'Compteur fioul estimé (L)'}

def num(v):
    if isinstance(v,bool):return None
    try: x=float(v)
    except (ValueError,TypeError,OverflowError):return None
    return x if math.isfinite(x) else None

def state(rows,eid,max_age=180):
    r=rows.get(eid,{})
    age=num(r.get('age')); v=r.get('s')
    valid=r.get('q')=='ok' and age is not None and -5<=age<=max_age and (isinstance(v,str) or num(v) is not None)
    return {'value':v if valid else None,'age_seconds':age,'quality':'ok' if valid else 'unconfirmed_or_stale'}

def proof(rows,now):
    r=rows.get('sensor.diematic_read_confirmation',{}); a=r.get('a',{}); ts=num(r.get('s')); d=num(a.get('zone_c_departure_temp'))
    return {'value':d,'read_at':ts,'quality':'confirmed'} if r.get('q')=='ok' and ts is not None and ts==num(a.get('read_at')) and 0<=now-ts<=120 and d is not None and 0<=d<=100 else {'value':None,'read_at':None,'quality':'unconfirmed'}

class Preview:
    def __init__(self,clock=time.time):
        self.clock=clock; self.lock=threading.Lock(); self.events=deque(maxlen=200);self.current=None; self.previous={}; self.last_ts=None;self.error=None
    def observe(self,ts,rows):
        if num(ts) is None:raise ValueError('invalid observation timestamp')
        with self.lock:
            if self.last_ts is not None and ts<=self.last_ts:return
            if self.last_ts is not None and ts-self.last_ts>95:self.previous={}
            vals={k:state(rows,k,900) for k in WATCH}; rooms={}
            for k,label in ROOMS.items():
                r=rows.get(k,{}); mode=state(rows,k,900); attrs=r.get('a',{});t=num(attrs.get('current_temperature')); cmd=num(attrs.get('temperature'))
                ok=mode['value'] is not None
                rooms[k]={'label':label,'temperature_c':t if ok and t is not None and 5<=t<=35 else None,'command_c':cmd if ok and cmd is not None and 5<=cmd<=35 else None,'mode':mode['value'],'age_seconds':mode['age_seconds']}
                vals[k+':command']={'value':rooms[k]['command_c']}; vals[k+':mode']={'value':rooms[k]['mode']}
            for k,v in vals.items():
                x=v['value']; p=self.previous.get(k)
                if x is None:self.previous.pop(k,None);continue
                if p and p[0]!=x:
                    self.events.append({'entity':k,'label':WATCH.get(k,k),'old':p[0],'new':x,'observed_at':ts,'previous_observed_at':p[1],'origin':'unknown','type':'observed_change_not_ia_command'})
                self.previous[k]=(x,ts)
            self.current={'observed_at':ts,'rooms':rooms,'confirmed_departure':proof(rows,ts),'metrics':{label:state(rows,k,600 if k in ('sensor.fioul_suivi_fin_total','sensor.chauffe_eau_puissance') else 180) for k,label in METRICS.items()},'settings':{WATCH[k]:v for k,v in vals.items() if k in WATCH}}
            self.last_ts=ts;self.error=None
    def view(self,settings_journal=None,energy=None):
        with self.lock:
            current=copy.deepcopy(self.current); events=list(self.events);err=self.error
        age=self.clock()-current['observed_at'] if current else None
        live=not err and age is not None and 0<=age<=120
        # Do not publish old values as current; explicitly separate last observation.
        return {'control':False,'mode':'read_only_preview','snapshot_live':live,'snapshot_age_seconds':age,'last_observation':current,'error':err,'observed_changes_session':events,'settings_journal':copy.deepcopy(settings_journal or {}),'energy_observation':copy.deepcopy(energy or {}),'decisions':[],'note':'Observations et journal existants. Aucune décision 2.0 exécutée ni économie attribuée. Les changements observés ont une origine non vérifiée.'}
    def fail(self):
        with self.lock:self.error='collecte interrompue';self.previous={}

PAGE=Path(__file__).with_name('decision_preview.html')

def page():return PAGE.read_bytes()
