"""Fixed, disabled-by-default HA Supervisor transport for the Salon TV pilot.

No API calls at import; callers must supply a verified per-write guard. HTTP
and HA cached state do not prove physical application or native expiry.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import math
import re
import time
from types import MappingProxyType
from urllib import request

ROOM="climate.salon_tv"
OLD_REGULATOR="83c464de_chauffage_c_regulateur"
_ALLOWED_TARGETS=(21.5,22.0)
_DAYS=("monday","tuesday","wednesday","thursday","friday","saturday","sunday")
_ROOT="http://supervisor"
_CORE=_ROOT+"/core/api"
_ROOM_URL=_CORE+"/states/"+ROOM
_SERVICE_URL=_CORE+"/services/climate/set_temperature"
_OLD_URL=_ROOT+"/addons/"+OLD_REGULATOR+"/info"
_MODE_URLS=tuple((key,_CORE+"/states/"+entity,entity) for key,entity in (
    ("room_mode","select.salon_tv_mode"),("house_mode","select.meylan_house_mode"),
    ("house_state","sensor.meylan_house_state")))
_MAX_BYTES=256*1024
_MAX_AGE_S=180
_MAX_REPORT_AGE_S=420
_TIMEOUT_S=4
_OPTIMISTIC_WINDOW_S=30

@dataclass(frozen=True)
class RoomSnapshot:
    entity: str
    mode: str
    room_state: str
    target_c: float
    current_c: float
    reported_at: float
    updated_at: float
    observed_at: float
    context_id: str | None
    schedule: object
    at_home_setpoint: float
    away_setpoint: float

    @property
    def prior_change_token(self):
        return (self.updated_at,self.context_id)

@dataclass(frozen=True)
class DanfossModes:
    room_mode: str
    house_mode: str
    house_state: str
    observed_at: float

    @property
    def permits_pilot(self):
        return (self.room_mode,self.house_mode,self.house_state)==("schedule","schedule","at_home")

@dataclass(frozen=True)
class WriteOutcome:
    status: str
    issued_at: float | None = None
    context_id: str | None = None
    snapshot: RoomSnapshot | None = None
    optimistic_window: bool = False

    @property
    def physical_confirmed(self):
        return False

class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self,*_args,**_kwargs):
        return None

def _safe_opener():
    # Ignore all process proxy environment variables; never forward token or
    # POST payload on a redirect, including to a different supervisor path.
    return request.build_opener(request.ProxyHandler({}),_NoRedirect()).open

def _json_unique(pairs):
    out={}
    for k,v in pairs:
        if k in out:
            raise ValueError("ambiguous response")
        out[k]=v
    return out

def _number(x,lo,hi):
    return float(x) if type(x) in (float,int) and math.isfinite(x) and lo<=x<=hi else None

def _allowed(entity,target):
    return isinstance(entity,str) and entity==ROOM and _number(target,0,40) in _ALLOWED_TARGETS

def _time(x):
    if not isinstance(x,str) or len(x)>40:
        return None
    try:
        d=datetime.fromisoformat(x.replace("Z","+00:00"))
        return d.timestamp() if d.tzinfo is not None else None
    except (ValueError,TypeError,OverflowError,OSError):
        return None

def _context(row):
    x=row.get("context")
    x=x.get("id") if isinstance(x,dict) else None
    return x if isinstance(x,str) and re.fullmatch(r"[A-Za-z0-9_-]{16,64}",x) else None

def _current(row,entity,now):
    if not isinstance(row,dict) or row.get("entity_id")!=entity:
        return None
    reported,updated=(_time(row.get(k)) for k in ("last_reported","last_updated"))
    if (None in (reported,updated) or not -5<=now-reported<=_MAX_REPORT_AGE_S or
            not 0<=updated<=reported):
        return None
    return reported,updated

def _schedule(x):
    if not isinstance(x,dict) or set(x)!=set(_DAYS):
        return None
    res={}
    for d in _DAYS:
        p=x[d]
        if not isinstance(p,list) or len(p)>12:
            return None
        values=[]
        for v in p:
            if not isinstance(v,str) or not re.fullmatch(r"\d{2}:\d{2}-\d{2}:\d{2}",v):
                return None
            a,b=v.split("-")
            h,m,i,j=(int(z) for z in (a[:2],a[3:],b[:2],b[3:]))
            if not (0<=h<24 and 0<=m<60 and 0<=i<=24 and 0<=j<60 and (i<24 or j==0)):
                return None
            start,end=h*60+m,i*60+j
            if end<=start or values and start<values[-1][1]:
                return None
            values.append((start,end))
        res[d]=tuple(p)
    return MappingProxyType(res)

class SupervisedTransport:
    def __init__(self,token,guard=None,opener=None,clock=time.time):
        self._token=token if isinstance(token,str) and re.fullmatch(r"[A-Za-z0-9._~-]{1,4096}",token) else None
        self._guard=guard
        self._open=opener or _safe_opener()
        self._clock=clock

    def _allow(self):
        try:return self._guard is not None and self._guard() is True
        except Exception:return False

    def _request(self,method,url,payload=None):
        if self._token is None:
            return None,None
        if not ((method=="GET" and url in (_ROOM_URL,_OLD_URL,*[u for _,u,_ in _MODE_URLS]) and payload is None)
                or (method=="POST" and url==_SERVICE_URL and isinstance(payload,dict) and
                    set(payload)=={"entity_id","temperature"} and _allowed(payload["entity_id"],payload["temperature"]))):
            return None,None
        try:
            q=request.Request(url,data=json.dumps(payload,allow_nan=False).encode() if payload is not None else None,
                method=method,headers={"Authorization":"Bearer "+self._token,
                    "Accept":"application/json","Content-Type":"application/json",
                    "Cache-Control":"no-cache, no-store","Pragma":"no-cache"})
            with self._open(q,timeout=_TIMEOUT_S) as result:
                if result.geturl()!=url:
                    return None,None
                status=result.getcode()
                if status not in (200,204) or (method=="GET" and status!=200):
                    return status,None
                age=result.headers.get("Age")
                if method=="GET" and age not in (None,"0"):
                    return None,None
                raw=result.read(_MAX_BYTES+1)
                if len(raw)>_MAX_BYTES or not raw:
                    return status,None
                return status,json.loads(raw,object_pairs_hook=_json_unique)
        except Exception:
            # Never include transport errors, URLs, response data or token in
            # application diagnostics. A POST caught here may have executed.
            return None,None

    def read_room(self,entity):
        if entity!=ROOM or not isinstance(entity,str):
            return None
        _,row=self._request("GET",_ROOM_URL)
        now=self._clock()
        epochs=_current(row,entity,now)
        a=row.get("attributes") if epochs is not None else None
        if not isinstance(a,dict) or row.get("state") not in ("auto","heat"):
            return None
        room_state=a.get("room_state")
        if not isinstance(room_state,str) or not re.fullmatch(r"[A-Za-z-]{1,32}",room_state):
            return None
        target,current,at_home,away=(_number(a.get(k),5,35) for k in
            ("temperature","current_temperature","at_home_setpoint","away_setpoint"))
        schedule=_schedule(a.get("schedule"))
        if None in (target,current,at_home,away,schedule):
            return None
        return RoomSnapshot(entity,row["state"],room_state,target,current,*epochs,now,_context(row),schedule,at_home,away)

    def read_danfoss_modes(self):
        values={}
        start=self._clock()
        for key,url,entity in _MODE_URLS:
            _,row=self._request("GET",url)
            if _current(row,entity,self._clock()) is None:
                return None
            val=row.get("state")
            if not isinstance(val,str) or not re.fullmatch(r"[a-z_]{1,20}",val):
                return None
            values[key]=val
        now=self._clock()
        if not 0<=now-start<=3*_TIMEOUT_S:
            return None
        return DanfossModes(**values,observed_at=now)

    def old_regulator_stopped(self):
        start=self._clock()
        status,row=self._request("GET",_OLD_URL)
        if not 0<=self._clock()-start<=_TIMEOUT_S:
            return False
        data=row.get("data") if isinstance(row,dict) and row.get("result")=="ok" else None
        return bool(status==200 and isinstance(data,dict) and data.get("slug")==OLD_REGULATOR
            and data.get("state")=="stopped" and data.get("boot")=="manual")

    @staticmethod
    def _comparable(previous,current):
        return (isinstance(previous,RoomSnapshot) and current is not None
            and previous.entity==current.entity==ROOM and previous.mode==current.mode=="auto"
            and previous.room_state==current.room_state=="Normal" and previous.schedule==current.schedule
            and previous.at_home_setpoint==current.at_home_setpoint and previous.away_setpoint==current.away_setpoint)

    def set_temperature(self,entity,target,expected):
        if not _allowed(entity,target) or self._token is None or not self._allow():
            return WriteOutcome("denied")
        if not isinstance(expected,RoomSnapshot) or not 0<=self._clock()-expected.observed_at<=_MAX_AGE_S:
            return WriteOutcome("stale_or_ambiguous")
        native=self.read_danfoss_modes()
        current=self.read_room(entity)
        if native is None or not native.permits_pilot or not self._comparable(expected,current):
            return WriteOutcome("stale_or_ambiguous")
        if current.prior_change_token!=expected.prior_change_token or current.target_c!=expected.target_c:
            return WriteOutcome("stale_or_ambiguous",snapshot=current)
        if current.target_c==target:
            return WriteOutcome("unchanged",snapshot=current)
        # Re-read official Supervisor state immediately before the final
        # injected guard/POST; still not a transactional inter-add-on lock.
        if not self.old_regulator_stopped() or not self._allow():
            return WriteOutcome("denied")
        issued=self._clock()
        if not (0<=issued-current.observed_at<=2*_TIMEOUT_S and
                0<=issued-native.observed_at<=4*_TIMEOUT_S):
            return WriteOutcome("stale_or_ambiguous")
        status,data=self._request("POST",_SERVICE_URL,{"entity_id":ROOM,"temperature":float(target)})
        context=None
        if isinstance(data,list):
            matches=[x for x in data if isinstance(x,dict) and x.get("entity_id")==ROOM]
            if len(matches)==1:
                a=matches[0].get("attributes")
                if isinstance(a,dict) and _number(a.get("temperature"),0,40)==target:
                    context=_context(matches[0])
        return WriteOutcome("dispatch_accepted" if status in (200,204) else "dispatch_unknown",issued,context,current)

    def verify_target(self,entity,target,previous,issued_at,context_id=None):
        now=self._clock()
        if (not _allowed(entity,target) or not isinstance(previous,RoomSnapshot)
                or _number(issued_at,0,float("inf")) is None or not 0<=now-issued_at<=_MAX_AGE_S
                or previous.target_c==target or not 0<=issued_at-previous.observed_at<=_MAX_AGE_S):
            return WriteOutcome("stale_or_ambiguous")
        native=self.read_danfoss_modes()
        row=self.read_room(entity)
        if native is None or not native.permits_pilot or not self._comparable(previous,row):
            return WriteOutcome("stale_or_ambiguous",issued_at,context_id,row)
        if row.target_c!=target:
            return WriteOutcome("verification_pending" if row.prior_change_token==previous.prior_change_token
                else "stale_or_ambiguous",issued_at,context_id,row)
        if (row.updated_at<=max(issued_at,previous.updated_at) or row.reported_at<=issued_at
                or row.prior_change_token==previous.prior_change_token):
            return WriteOutcome("stale_or_ambiguous",issued_at,context_id,row)
        correlated=bool(context_id and row.context_id==context_id)
        return WriteOutcome("ha_observed" if correlated else "ha_observed_unattributed",issued_at,row.context_id,row,
                            optimistic_window=(now-issued_at<=_OPTIMISTIC_WINDOW_S))
