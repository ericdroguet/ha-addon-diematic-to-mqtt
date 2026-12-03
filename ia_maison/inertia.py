"""Room response estimates and locally cached forecast context; read-only."""
import datetime as dt
import math
from zoneinfo import ZoneInfo
import thermal
import weather_forecast

WX="sensor.chauffage_c_solaire_prevision_historique"
MODE="select.meylan_house_mode"
STATE="sensor.meylan_house_state"
DAYS=("monday","tuesday","wednesday","thursday","friday","saturday","sunday")

def num(x):
    try:
        v=float(x)
        return v if not isinstance(x,bool) and math.isfinite(v) else None
    except (TypeError,ValueError,OverflowError):return None

def stamp(x):
    try:return dt.datetime.fromisoformat(x.replace("Z","+00:00")).timestamp()
    except (ValueError,AttributeError,TypeError):return None

def context_attrs(eid,a):
    out={}
    if eid.startswith("climate."):
        for k in ("at_home_setpoint","away_setpoint"):
            v=num(a.get(k))
            if v is not None and 5<=v<=35:out[k]=v
        if isinstance(a.get("room_state"),str):out["room_state"]=a["room_state"][:40]
        s=a.get("schedule")
        if isinstance(s,dict) and all(isinstance(s.get(d),list) and len(s[d])<=12 and all(isinstance(v,str) and len(v)==11 for v in s[d]) for d in DAYS):
            out["schedule"]={d:s[d] for d in DAYS}
    if eid==WX:
        out["issued"]=stamp(a.get("issued"));out["hourly"]=[]
        for q in a.get("hourly",[])[:72] if isinstance(a.get("hourly"),list) else []:
            if not isinstance(q,dict):continue
            t=stamp(q.get("time"));v=num(q.get("temp"))
            if t is not None and v is not None and -40<=v<=55:
                out["hourly"].append({"t":t,"temp":v,**{k:num(q.get(k)) for k in ("ghi","wind","cloud")}})
    return out

def target(rows,eid,t):
    r=rows.get(eid,{});a=r.get("a",{});current=num(a.get("temperature"))
    if r.get("q")!="ok" or current is None:return None,"unknown"
    if r.get("s")=="heat":return current,"manual_assumed_constant"
    if (r.get("s")!="auto" or a.get("room_state")!="Normal" or rows.get(MODE,{}).get("s")!="schedule" or rows.get(STATE,{}).get("s") not in ("at_home","asleep")):
        return current,"current_assumed_constant"
    hi=num(a.get("at_home_setpoint"));lo=num(a.get("away_setpoint"))
    if hi is None or lo is None:return current,"current_assumed_constant"
    local=dt.datetime.fromtimestamp(t,ZoneInfo("Europe/Paris"));minute=60*local.hour+local.minute
    def mins(v):
        h,m=map(int,v.split(":"))
        if not (0<=h<=24 and 0<=m<60 and (h<24 or m==0)):raise ValueError("time")
        return 60*h+m
    try:
        for z in a["schedule"][DAYS[local.weekday()]]:
            start,end=map(mins,z.split("-"))
            if start<=minute<end:return hi,"weekly_danfoss"
        return lo,"weekly_danfoss"
    except (KeyError,TypeError,ValueError):return current,"current_assumed_constant"

def weather(rows,now,t):
    independent=weather_forecast.sample(rows,now,t)
    if independent is not None:
        return independent
    r=rows.get(WX,{});a=r.get("a",{});issued=num(a.get("issued"))
    if r.get("q")!="ok" or issued is None or not 0<=now-issued<=10800 or t<now:return None
    vals=[q for q in a.get("hourly",[]) if isinstance(q,dict) and num(q.get("t")) is not None]
    if not vals:return None
    q=min(vals,key=lambda q:abs(q["t"]-t))
    return {**q,"source":"legacy_ha","retrieved_at":issued} if abs(q["t"]-t)<=3600 and num(q.get("temp")) is not None else None

def val(rows,eid):
    r=thermal.fresh(rows,eid,1800)
    return num(r.get("s")) if r else None

class Inertia:
    """Separate observed 30-min night windows (10 min residual), heating/residual/cooling.
    Effective room response, not isolated building fabric or measured watts."""
    def __init__(self,saved=None):
        self.rooms=saved if isinstance(saved,dict) else {}
        self.pending={};self.memory={};self.last=None
    def observe(self,now,rows,profiles):
        gap=now-self.last if self.last is not None else 0
        if not 0<gap<=180:self.pending.clear();self.memory.clear()
        self.last=now
        ext=val(rows,"sensor.ext_temp");dep=val(rows,"sensor.zone_c_departure_temp")
        pump=thermal.fresh(rows,"binary_sensor.zone_c_pump",1800)
        elev=thermal.solar_context(rows).get("elevation")
        if ext is None or dep is None or not pump or pump.get("s") not in ("on","off") or elev is None or elev>0:
            self.pending.clear();self.memory.clear();return
        for eid,p in profiles.items():
            r=rows.get(eid,{});a=r.get("a",{});t=num(a.get("current_temperature"));action=a.get("hvac_action")
            ac_ok=all(rows.get(e,{}).get("q")=="ok" and (rows[e].get("s")=="off" or rows[e].get("a",{}).get("hvac_action")=="idle") for e in p.get("air_conditioners",[]))
            if r.get("q")!="ok" or t is None or not 5<=t<=35 or action not in ("heating","idle","off") or not ac_ok:
                self.pending.pop(eid,None);self.memory.pop(eid,None);continue
            on=bool(pump["s"]=="on" and (action=="heating" or p.get("manual_emitters",0)>0))
            old=self.memory.get(eid)
            if on:self.memory[eid]=(now,True)
            elif old is None:self.memory[eid]=(now,False)
            phase="heating" if on else "residual" if self.memory[eid][1] and now-self.memory[eid][0]<1800 else "cooling" if now-self.memory[eid][0]>=1800 else "unknown"
            sig=thermal.signature(p);m=self.rooms.get(eid)
            if not m or m.get("signature")!=sig:
                m=self.rooms[eid]={"signature":sig,"phases":{k:{"n":0,"sum_rate":0.,"xx":0.,"xy":0.,"sum_diff":0.} for k in ("heating","residual","cooling")}}
                self.pending.pop(eid,None)
            q=self.pending.get(eid)
            if q and (q["phase"]!=phase or abs(t-q["last"])>1.5 or not 0<gap<=180):
                self.pending.pop(eid,None);q=None
            if phase=="unknown":continue
            if q:
                q["last"]=t;q["ext_sum"]+=ext*gap;q["seconds"]+=gap
                window=600 if phase=="residual" else 1800
                if now-q["t"]>=window:
                    elapsed=(now-q["t"])/3600
                    if elapsed<=(window+180)/3600 and abs(t-q["temp"])<=2 and q["seconds"]>0:
                        rate=(t-q["temp"])/elapsed
                        diff=q["ext_sum"]/q["seconds"]-(t+q["temp"])/2
                        z=m["phases"][phase];z["n"]+=1;z["sum_rate"]+=rate
                        z["xx"]+=diff*diff;z["xy"]+=diff*rate;z["sum_diff"]+=diff
                    self.pending.pop(eid,None);q=None
            if q is None:self.pending[eid]={"t":now,"temp":t,"last":t,"phase":phase,"ext_sum":0.,"seconds":0.}
    def report(self):
        out={}
        for eid,m in self.rooms.items():
            p=m["phases"];c=p["cooling"]
            k=c["xy"]/c["xx"] if c["n"]>=3 and c["xx"]>0 else None
            out[eid]={"phases":{key:{"windows":z["n"],"mean_c_per_hour":round(z["sum_rate"]/z["n"],3) if z["n"] else None} for key,z in p.items()},
                "effective_time_constant_h":round(1/k,1) if k is not None and k>.001 else None,
                "cooling_coefficient_per_hour":k if k is not None and k>0 else None,
                "validated":False,"scope":"night only; 10 min residual samples within assumed 30 min decay period; effective response incl neighbour and internal gains"}
        return out
    def scenarios(self,now,rows,profiles):
        out={}
        for eid,z in self.report().items():
            r=rows.get(eid,{});t=num(r.get("a",{}).get("current_temperature"))
            k=z["cooling_coefficient_per_hour"];h=self.rooms[eid]["phases"]["heating"]
            if eid not in profiles or profiles[eid].get("manual_emitters",0)>0 or h["n"]<3 or k is None or t is None or r.get("q")!="ok":continue
            gain=max(0.,(h["sum_rate"]-k*h["sum_diff"])/h["n"]);pred=t;hs={};daylight=False
            for i in range(1,73):
                tt=now+i*300;wx=weather(rows,now,tt);goal,source=target(rows,eid,tt)
                if wx is None or wx.get("temp") is None or goal is None:break
                daylight=daylight or (wx.get("ghi") is None or wx["ghi"]>20)
                pred+=(k*(wx["temp"]-pred)+gain*int(pred<goal))/12
                if i in (12,36,72):hs[str(i//12)]={"temperature_c":round(pred,2),"target_c":goal,"target_source":source,"outdoor_c":wx["temp"],"solar_not_modelled":daylight}
            if hs:out[eid]={"horizons":hs,"validated":False,"condition":"experimental; no solar, wind or residual term; constant heat proxy; no control"}
        return out
