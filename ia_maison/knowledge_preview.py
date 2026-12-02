"""Bounded read-only view of existing profiles, human knowledge and closed archives.
No external requests, no migration, no inference of missing geometry or provenance.
"""
import copy, datetime as dt, gzip, json, math, re, threading
from pathlib import Path
from decision_preview import num, state, proof, ROOMS
HOUR=re.compile(r'^[0-9]{8}-[0-9]{2}$')
NAME=re.compile(r'^obs-([0-9]{8}-[0-9]{2})-[a-f0-9]{10}\.jsonl\.gz$')
MAX_BYTES=16*1024*1024
MAX_LINE=512*1024
MAX_FILES=32
MAX_ROWS=300
MAX_HOURS=9000
LOCK=threading.Lock()

def hour_key(ts):return dt.datetime.fromtimestamp(ts,dt.timezone.utc).strftime('%Y%m%d-%H')

def valid_hour(s):
    if not isinstance(s,str) or not HOUR.fullmatch(s):return False
    try:dt.datetime.strptime(s,'%Y%m%d-%H');return True
    except ValueError:return False

def reference(profiles, knowledge):
    p=profiles.get('rooms') if isinstance(profiles,dict) and profiles.get('schema')==1 else None
    k=knowledge.get('entities') if isinstance(knowledge,dict) and knowledge.get('schema')==1 else None
    events=knowledge.get('events') if isinstance(knowledge,dict) and knowledge.get('schema')==1 else None
    p=p if isinstance(p,dict) else None;k=k if isinstance(k,dict) else None
    return {'control':False,'profiles_status':'unavailable' if p is None else 'loaded' if p else 'empty',
            'profiles':copy.deepcopy(p),'room_count':len(p) if p is not None else None,
            'area_known_count':sum(isinstance(v,dict) and num(v.get('area_m2')) is not None for v in p.values()) if p is not None else None,
            'knowledge_status':'unavailable' if k is None else 'loaded' if k or events else 'empty',
            'annotation_count':len(k) if k is not None else None,
            'event_count':len(events) if isinstance(events,list) else None,
            'recent_human_events':copy.deepcopy(events[-30:]) if isinstance(events,list) else None,
            'sources':['thermal_profiles.json (loaded memory)','human_knowledge.json (loaded memory)'],
            'plans_status':'not_imported_or_verified','note':'Profils existants, pas de surfaces inventées. Les plans et fichiers externes ne sont pas importés.'}

def archive_index(root,now):
    hours={}; current=hour_key(now); ignored=0; truncated=False
    for p in Path(root).glob('obs-*.jsonl.gz'):
        m=NAME.fullmatch(p.name)
        if not m or p.is_symlink() or not p.is_file():ignored+=1;continue
        h=m.group(1)
        if not valid_hour(h) or h>=current:continue
        if h not in hours and len(hours)>=MAX_HOURS:truncated=True;continue
        hours[h]=hours.get(h,0)+1
    return {'control':False,'timezone':'UTC','hours':[{'hour':h,'files':hours[h]} for h in sorted(hours,reverse=True)],'ignored_names':ignored,'truncated':truncated,'current_hour_excluded':current}

def archive_hour(root,h,now,rooms):
    if not valid_hour(h) or h>=hour_key(now):raise ValueError('Heure UTC fermée requise')
    if not LOCK.acquire(blocking=False):return {'status':'busy','control':False}
    try:
        selected=sorted(p for p in Path(root).glob('obs-'+h+'-*.jsonl.gz') if NAME.fullmatch(p.name) and not p.is_symlink() and p.is_file())
        nfiles=len(selected); data=[]; errors=0; total=0; partial=nfiles>MAX_FILES; seen=set(); duplicates=set()
        for p in selected[:MAX_FILES]:
            try:
                with gzip.open(p,'rb') as f:
                    while True:
                        raw=f.readline(MAX_LINE+1)
                        if not raw:break
                        total+=len(raw)
                        if len(raw)>MAX_LINE or total>MAX_BYTES:partial=True;break
                        try:
                            row=json.loads(raw);t=num(row.get('ts'));r=row.get('entities')
                            if row.get('schema')!=1 or t is None or hour_key(t)!=h or not isinstance(r,dict):raise ValueError('schema')
                            if t in seen:duplicates.add(t);continue
                            seen.add(t)
                            if len(data)>=MAX_ROWS:partial=True;break
                            values={}
                            for eid in rooms:
                                v=r.get(eid,{})
                                if not isinstance(v,dict):continue
                                m=state(r,eid,900);a=v.get('a',{})
                                temp=num(a.get('current_temperature')) if isinstance(a,dict) else None;cmd=num(a.get('temperature')) if isinstance(a,dict) else None
                                values[eid]={'temperature_c':temp if m['value'] is not None and temp is not None and 5<=temp<=35 else None,'command_c':cmd if m['value'] is not None and cmd is not None and 5<=cmd<=35 else None,'mode':m['value']}
                            data.append({'observed_at':t,'boot':row.get('boot') if isinstance(row.get('boot'),str) else None,'rooms':values,'departure':proof(r,t),'fuel_l_estimated':state(r,'sensor.fioul_suivi_fin_total',600),'ecs_c':state(r,'sensor.hot_water_temp',180),'ecs_w':state(r,'sensor.chauffe_eau_puissance',600)})
                        except (ValueError,TypeError,AttributeError,OverflowError,OSError):errors+=1
                        if partial and (total>MAX_BYTES or len(data)>=MAX_ROWS):break
            except (OSError,EOFError,ValueError):errors+=1
            if total>MAX_BYTES or len(data)>=MAX_ROWS:partial=True;break
        data=sorted((r for r in data if r['observed_at'] not in duplicates),key=lambda r:r['observed_at'])
        return {'control':False,'status':'partial' if partial or errors or duplicates else 'complete' if nfiles else 'empty','hour':h,'timezone':'UTC','files':nfiles,'errors':errors,'duplicate_timestamps_excluded':len(duplicates),'rows':data,'count':len(data),'historical_only':True,'note':'Anciennes observations, pas des mesures actuelles. Aucun essai causal validé.'}
    finally:LOCK.release()
