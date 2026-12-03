"""Reviewed native weekly schedule: never use the temporary command as comfort."""
from datetime import datetime, time, timedelta
from hashlib import sha256
import json
import re
from zoneinfo import ZoneInfo
PARIS=ZoneInfo("Europe/Paris")
DAYS=("monday","tuesday","wednesday","thursday","friday","saturday","sunday")
PERIOD=re.compile(r"^(\d\d):(\d\d)-(\d\d):(\d\d)$")

def read_schedule(schedule, comfort, reduced, now):
    if not isinstance(schedule,dict) or set(schedule)!=set(DAYS) or comfort!=21.5 or type(reduced) not in (int,float) or not 6<=reduced<comfort:
        return None
    periods={}
    for day in DAYS:
        items=schedule[day]
        if not isinstance(items,(tuple,list)) or not 0<=len(items)<=8:
            return None
        periods[day]=[]
        for value in items:
            if not isinstance(value,str) or not (m:=PERIOD.fullmatch(value)):
                return None
            h,mn,h2,m2=map(int,m.groups())
            a,b=h*60+mn,h2*60+m2
            if h>=24 or mn>=60 or h2>24 or m2>=60 or b>1440 or b<=a:
                return None   # unsupported midnight/invalid entries: abstain
            periods[day].append((a,b))
        if periods[day]!=sorted(periods[day]) or any(b>=c for (_,b),(c,_) in zip(periods[day],periods[day][1:])):
            return None
    try:
        local=datetime.fromtimestamp(now,PARIS)
    except (ValueError,OverflowError,OSError):
        return None
    for a,b in periods[DAYS[local.weekday()]]:
        if a<=local.hour*60+local.minute<b:
            day=datetime.combine(local.date(),time(),PARIS)
            transition=(day+timedelta(minutes=b)).timestamp()
            # DST midnight-edge schedules are intentionally not needed by pilot;
            # only the published local continuous comfortable period is used.
            identity=sha256(json.dumps([periods,comfort,reduced],sort_keys=True).encode()).hexdigest()
            return identity,transition,comfort
    return None
