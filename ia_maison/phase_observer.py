"""Diagnostic-only binding from existing IA Maison observations."""
from collections import deque
import hydraulic
import inertia
from thermal_episode import classify

_PUMP = "binary_sensor.zone_c_pump"
_CIRCUIT = (hydraulic.D, hydraulic.R, hydraulic.P+"debit_estime",
            hydraulic.P+"compteur_vie_module")

def _age(row, cap):
    age = hydraulic.num(row.get("age"))
    return max(0,age) if age is not None and -5 <= age <= cap else None

def phase_input(now, rows, eid, profile, hs):
    room = hydraulic.fresh(rows,eid,hydraulic.ROOM_MAX_AGE) or {}
    attrs = room.get("a",{})
    pump = hydraulic.fresh(rows,_PUMP) or {}
    pump_age = _age(pump,180) if pump.get("freshness_source")=="modbus_confirmed" else None
    pump_on = (pump.get("s")=="on") if pump_age is not None and pump.get("s") in ("on","off") else None
    ages = [_age(hydraulic.fresh(rows,key) or {},180) for key in _CIRCUIT]
    hs = hs or {}
    valid = hs.get("kw") is not None and hs.get("heartbeat_confirmed") is True and all(x is not None for x in ages)
    valid = valid and pump_on is not None and hs.get("pump")==int(pump_on)
    age = max(pump_age,*ages) if valid else pump_age if pump_on is False else None
    ext = hydraulic.fresh(rows,"sensor.ext_temp",1800) or {}
    ext_age = _age(ext,1800) if ext.get("freshness_source")=="modbus_confirmed" else None
    target, target_source = inertia.target(rows,eid,now)
    ac = [hydraulic.fresh(rows,key,180) or {} for key in profile.get("air_conditioners",())]
    ac_active = True if any(z.get("a",{}).get("hvac_action") in ("heating","cooling","drying") for z in ac) else None
    if ac_active is None and ac and all(z.get("s")=="off" or z.get("a",{}).get("hvac_action")=="idle" for z in ac):
        ac_active = False
    return dict(t=now,room_c=attrs.get("current_temperature"),room_age_s=_age(room,hydraulic.ROOM_MAX_AGE),
                thermostat_action=attrs.get("hvac_action"),policy_target_c=target if target_source=="weekly_danfoss" else None,
                supply_c=hs.get("supply") if valid else None,return_c=hs.get("return") if valid else None,
                flow_m3h=hs.get("flow") if valid else None,circuit_age_s=age,pump_on=pump_on,
                outdoor_c=ext.get("s") if ext_age is not None else None,outdoor_age_s=ext_age,ac_active=ac_active)

def empty_view(status):
    return {"status":status,"control":False,"deployable":False,"rooms":{}}

class PhaseObserver:
    def __init__(self):
        self.reset()

    def reset(self):
        self.windows={}

    def step(self,now,rows,profiles,hs):
        next_windows={}
        result=empty_view("observation")
        result["ecs_primary_active"]={0:False,1:True}.get((hs or {}).get("ecs"))
        for eid in sorted(profiles)[:100]: # profile schema bound
            q=self.windows.get(eid) or deque(maxlen=121)
            if q and not 0 < now-q[-1]["t"] <= 180:
                q.clear()
            while q and now-q[0]["t"]>1800:
                q.popleft()
            q.append(phase_input(now,rows,eid,profiles[eid],hs))
            result["rooms"][eid]=classify(q)
            next_windows[eid]=q
        self.windows=next_windows
        return result
