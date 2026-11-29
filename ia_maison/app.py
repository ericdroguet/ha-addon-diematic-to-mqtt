"""Read-only local observation. No HA service calls, no external API."""
import datetime as dt
import gzip
import json
import logging
import math
import os
from pathlib import Path
import shutil
import threading
import time
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import thermal

LOG = logging.getLogger("ia_maison")
DATA = Path("/data/observation")
DOMAINS = {"sensor", "binary_sensor", "climate", "switch", "number", "select",
           "input_boolean", "input_number", "cover", "weather", "fan", "light",
           "humidifier", "water_heater", "device_tracker", "person", "sun"}
PRIVATE = {"device_tracker", "person"}
ATTRS = {"current_temperature", "temperature", "target_temp_high", "target_temp_low",
         "current_humidity", "humidity", "hvac_action", "hvac_mode", "preset_mode",
         "current_position", "percentage", "wind_speed", "pressure", "cloud_coverage",
         "temperature_unit", "unit_of_measurement", "device_class", "state_class",
         "dew_point", "apparent_temperature", "elevation", "azimuth"}
ENUMS = {"on", "off", "open", "closed", "opening", "closing", "heat", "cool",
         "heat_cool", "auto", "idle", "heating", "cooling", "dry", "fan_only",
         "unavailable", "unknown", "home", "not_home", "above_horizon",
         "below_horizon", "bleu", "blanc", "rouge", "hp", "hc", "active",
         "paused", "standby", "normal", "comfort", "eco", "away", "sleep",
         "manual", "temp", "sunny", "clear-night", "cloudy", "partlycloudy",
         "rainy", "pouring", "snowy", "fog", "windy", "exceptional"}
EXCLUDE_ROOMS = {"climate.zone_c_climate", "climate.hot_water_climate", "climate.pac_piscine",
                 "climate.chambre_valeric", "climate.chambre", "climate.cuisine",
                 "climate.eve_thermo_20ebp1701", "climate.eve_thermo_20ebp1701_2",
                 "climate.droguet"}
HORIZON = 1800
BOOT = uuid.uuid4().hex[:10]
def installed_version():
    import re
    try:
        manifest=Path(__file__).with_name("config.yaml").read_text(encoding="utf-8")
        match=re.search(r'^version:\s*"([0-9]+\.[0-9]+\.[0-9]+)"\s*
LOCK = threading.Lock()

def number(x):
    if isinstance(x, bool) or x is None:
        return None
    try:
        n = float(x)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError, OverflowError):
        return None

def timestamp(s):
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError, TypeError, OverflowError):
        return None

def scalar(v):
    n = number(v)
    if n is not None:
        return n
    if isinstance(v, str) and v.lower() in ENUMS:
        return v.lower()
    return None


# Source-specific freshness: unchanged MQTT states remain valid if an actual
# complete Modbus read confirms them. Keep original HA report age for audit.
DIEMATIC_PROOF = "sensor.diematic_read_confirmation"
DIEMATIC_KEYS = {
    "sensor."+k:k for k in ("ext_temp","boiler_temp","zone_c_departure_temp",
                             "hot_water_temp","zone_c_target_temp")
}
DIEMATIC_KEYS.update({"binary_sensor."+k:k for k in ("hot_water_pump","zone_c_pump",
    "burner_stage1_command","burner_stage2_command","zone_c_valve_open_command","zone_c_valve_close_command")})
PROOF_MAX_AGE=180

def confirm_diematic(rows, now):
    proof=rows.get(DIEMATIC_PROOF)
    if proof is None:
        return {"status":"not_available","confirmed":0}
    stamp=number(proof.get("s"))
    attrs=proof.get("a",{})
    attr_stamp=number(attrs.get("read_at"))
    age=now-stamp if stamp is not None else None
    live=proof.get("q")=="ok" and age is not None and -5<=age<=PROOF_MAX_AGE and stamp==attr_stamp
    proof["proof_status"]="live" if live else "stale_or_invalid"
    count=0
    for eid,key in DIEMATIC_KEYS.items():
        row=rows.get(eid)
        if row is None or row.get("q")!="ok":
            continue
        reported=row.get("age")
        row["reported_age"]=reported
        val=attrs.get(key)
        if live and val is not None:
            # The timestamp/value pair proves a matching stable state.
            # A newer valid HA report can precede the next minute proof.
            if row["s"]==val:
                row["age"]=round(max(0,age),1)
                row["freshness_source"]="modbus_confirmed"
                count+=1
                continue
            if reported is not None and -5<=reported<=min(PROOF_MAX_AGE,age+2):
                row["freshness_source"]="newer_ha_report"
                continue
        row["q"]="old_report" if not live else "unconfirmed"
        row["freshness_source"]="modbus_unconfirmed"
    return {"status":"live" if live else "stale_or_invalid","confirmed":count,
            "proof_age_seconds":round(age,1) if age is not None else None}

def clean(raw, now):
    out = {}
    for r in raw:
        eid = r.get("entity_id", "")
        domain = eid.split(".", 1)[0]
        if domain not in DOMAINS or not eid or len(eid) > 250:
            continue
        a = r.get("attributes") or {}
        state = scalar(r.get("state"))
        if domain in PRIVATE:
            state = "home" if state == "home" else "not_home" if state == "not_home" else None
        attrs = {}
        if domain not in PRIVATE:
            for k in ATTRS:
                if k not in a:
                    continue
                v = a[k]
                if k in {"unit_of_measurement", "temperature_unit", "device_class", "state_class"}:
                    if isinstance(v, str) and len(v) <= 40:
                        attrs[k] = v
                else:
                    val = scalar(v)
                    if val is not None:
                        attrs[k] = val
        if eid == DIEMATIC_PROOF:
            for k in ("read_at",*DIEMATIC_KEYS.values()):
                v=scalar(a.get(k))
                if v is not None:
                    attrs[k]=v
        report = timestamp(r.get("last_reported") or r.get("last_updated"))
        age = round(now - report, 1) if report is not None else None
        quality = "ok"
        if r.get("state") in {"unknown", "unavailable"}:
            quality = r["state"]
        elif age is None or age < -60:
            quality = "timestamp"
        elif domain == "climate" and age > 3600:
            quality = "old_report"
        elif state is None and not attrs:
            quality = "unsupported_state"
        out[eid] = {"s": state, "a": attrs, "age": age, "q": quality}
    confirm_diematic(out,now)
    return out

def read_states():
    # Only a GET of cached HA states: no service endpoint, no direct Netatmo polling.
    req = urllib.request.Request("http://supervisor/core/api/states",
          headers={"Authorization": "Bearer " + os.environ["SUPERVISOR_TOKEN"]},
          method="GET")
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = json.load(resp)
    if not isinstance(raw, list) or not raw:
        raise ValueError("empty or invalid HA snapshot")
    return raw

def atomic_json(path, data):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, allow_nan=False, separators=(",", ":"))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

def prune(root, days, max_bytes, now):
    files = sorted(root.glob("obs-*.jsonl.gz"), key=lambda p: p.stat().st_mtime)
    total = sum(p.stat().st_size for p in files)
    for p in files:
        st = p.stat()
        if st.st_mtime < now - days * 86400 or total > max_bytes:
            total -= st.st_size
            p.unlink()
    return total

def archive(root, row, now):
    if shutil.disk_usage(root).free < 5 * 1024**3:
        raise OSError("reserve disque de 5 Gio atteinte")
    hour = dt.datetime.fromtimestamp(now, dt.timezone.utc).strftime("%Y%m%d-%H")
    path = root / ("obs-" + hour + "-" + BOOT + ".jsonl.gz")
    # Each sample is a standalone gzip member with CRC; never append to a prior boot.
    payload = json.dumps(row, allow_nan=False, separators=(",", ":")).encode() + b"\n"
    blob = gzip.compress(payload, compresslevel=3)
    with path.open("ab") as f:
        f.write(blob)
        f.flush()
        os.fsync(f.fileno())
    return len(blob)

def value(rows, eid, lo, hi, max_age=None):
    r = rows.get(eid, {})
    if r.get("q") != "ok":
        return None
    if max_age is not None and (r.get("age") is None or not -60 <= r["age"] <= max_age):
        return None
    n = number(r.get("s"))
    return n if n is not None and lo <= n <= hi else None

def features(rows):
    ext = value(rows, "sensor.ext_temp", -40, 55, 1800)
    dep = value(rows, "sensor.zone_c_departure_temp", 0, 100, 1800)
    if ext is None or dep is None:
        return {}
    ecs = rows.get("binary_sensor.hot_water_pump", {})
    pump = rows.get("binary_sensor.zone_c_pump", {})
    if ecs.get("q") != "ok" or pump.get("q") != "ok" or ecs.get("s") not in ("on","off") or pump.get("s") not in ("on","off"):
        return {}
    out = {}
    for eid, r in rows.items():
        if not eid.startswith("climate.") or eid in EXCLUDE_ROOMS or r["q"] != "ok":
            continue
        a = r["a"]
        t, target = number(a.get("current_temperature")), number(a.get("temperature"))
        if t is None or target is None or not 5 <= t <= 35 or not 5 <= target <= 35:
            continue
        action = a.get("hvac_action")
        if action not in ("heating", "idle", "off"):
            continue
        heat = action == "heating"
        x = [1.0, (ext-t)/30, (dep-t)/60 if heat and pump["s"]=="on" else 0,
             float(heat), float(ecs["s"]=="on"), max(-1,min(1,(target-t)/5))]
        out[eid] = (t, target, x)
    return out

class Learner:
    """Online linear model of 30 minute temperature change, prequential scoring.
    Constant operating conditions only; not a causal model or MPC yet."""
    def __init__(self, saved=None):
        self.rooms = saved if isinstance(saved, dict) else {}
        self.pending = {}
        self.last = None
        self.settings = None

    def reset_pending(self):
        self.pending.clear()

    def observe(self, now, rows):
        setting_ids = ("sensor.zone_c_heating_slope", "sensor.trial_valve_band",
                       "number.zone_c_temp_day", "number.zone_c_temp_night")
        # Only slow physical settings invalidate training windows, not normal commands.
        settings = tuple(rows.get(i, {}).get("s") for i in setting_ids[:2])
        if self.last is None or not 0 < now-self.last <= 180 or settings != self.settings:
            self.reset_pending()
        self.last, self.settings = now, settings
        f = features(rows)
        for eid in list(self.pending):
            if eid not in f:
                self.pending.pop(eid)
        result = {}
        for eid, (t, target, x) in f.items():
            m = self.rooms.setdefault(eid, {"w":[0.0]*6, "n":0, "ae":0., "baseline_ae":0.})
            if not isinstance(m.get("w"), list) or len(m["w"]) != 6:
                m = self.rooms[eid] = {"w":[0.0]*6, "n":0, "ae":0., "baseline_ae":0.}
            p = self.pending.get(eid)
            if p and (abs(target-p["target"]) > .01 or abs(t-p["last_t"]) > 1.5):
                self.pending.pop(eid)
                p = None
            if p:
                p["last_t"] = t
                if now-p["time"] >= HORIZON:
                    self.pending.pop(eid)
                    if now-p["time"] <= HORIZON+180 and abs(t-p["t"]) <= 3:
                        y = t-p["t"]
                        err = y-p["pred"]
                        m["n"] += 1
                        m["ae"] += abs(err)
                        m["baseline_ae"] += abs(y)
                        norm = 0.1 + sum(v*v for v in p["x"])
                        m["w"] = [max(-3,min(3,w+0.15*err*v/norm))
                                  for w,v in zip(m["w"],p["x"])]
                    p = None
            pred = max(-3,min(3,sum(w*v for w,v in zip(m["w"],x))))
            if not p:
                self.pending[eid] = {"time":now,"t":t,"target":target,"x":x,
                                     "pred":pred,"last_t":t}
            n=m["n"]
            result[eid] = {"temperature":round(t,2), "prediction_30min":round(t+pred,2),
                           "samples":n,"mae":round(m["ae"]/n,3) if n else None,
                           "baseline_mae":round(m["baseline_ae"]/n,3) if n else None,
                           "validated":False}
        return result

def load_model(path):
    try:
        obj = json.loads(path.read_text())
        if obj.get("schema") != 1 or not isinstance(obj.get("rooms"),dict):
            raise ValueError("schema")
        valid = {}
        for k,m in obj["rooms"].items():
            if (isinstance(m,dict) and isinstance(m.get("w"),list) and len(m["w"])==6
                and all(number(v) is not None and abs(float(v))<=3 for v in m["w"])
                and isinstance(m.get("n"),int) and m["n"]>=0
                and all(number(m.get(a)) is not None and float(m[a])>=0 for a in ("ae","baseline_ae"))):
                valid[k] = m
        return valid
    except FileNotFoundError:
        return {}
    except Exception:
        LOG.warning("Modele illisible: reprise sans apprentissage historique")
        try:
            path.rename(path.with_name("model-corrupt-"+BOOT+".json"))
        except OSError:
            pass
        return {}


# Local, descriptive change journal. Never writes to HA or changes a setpoint.
# Readback entities only; normal thermostat schedules and burner actions are
# observations, not hardware-setting changes.
WATCH_SETTINGS = {
    "sensor.boiler_max_temp": (40, 100),
    "sensor.boiler_min_temp": (0, 100),
    "sensor.zone_c_heating_slope": (0, 5),
    "sensor.trial_valve_band": (0, 50),
    "sensor.trial_boiler_band": (0, 50),
    "sensor.boiler_valve_offset_readback": (0, 40),
    "sensor.trial_boiler_pump_delay": (0, 120),
    "sensor.trial_burner_delay": (0, 120),
    "sensor.trial_burner_min_run": (0, 120),
    "sensor.trial_ecs_pump_delay": (0, 120),
    "sensor.trial_ecs_priority": (0, 10),
    "sensor.trial_pump_heating_delay": (0, 120),
    "number.hot_water_temp_day": (10, 80),
    "number.hot_water_temp_night": (10, 80),
}
JOURNAL_DAYS = 7
JOURNAL_HOURS = (6, 24, 72)

def journal_flag(rows, eid):
    r = rows.get(eid, {})
    return int(r["s"] == "on") if r.get("q") == "ok" and r.get("s") in ("on", "off") else None

def journal_metrics(rows):
    rooms = []
    for eid, r in rows.items():
        if not eid.startswith("climate.") or eid in EXCLUDE_ROOMS or r.get("q") != "ok":
            continue
        a = r.get("a", {})
        temp, target = number(a.get("current_temperature")), number(a.get("temperature"))
        if temp is not None and target is not None and 5 <= temp <= 35 and 5 <= target <= 35:
            rooms.append((max(0, target-temp), a.get("hvac_action")))
    actions = [x[1] == "heating" for x in rooms if x[1] in ("heating", "idle", "off")]
    return {
        "outdoor": value(rows, "sensor.ext_temp", -40, 55, 1800),
        "boiler": value(rows, "sensor.boiler_temp", 0, 120, 1800),
        "ecs": value(rows, "sensor.hot_water_temp", 0, 100, 1800),
        "departure": value(rows, "sensor.zone_c_departure_temp", 0, 110, 1800),
        "cloud": number(rows.get("weather.forecast_maison", {}).get("a", {}).get("cloud_coverage"))
            if rows.get("weather.forecast_maison", {}).get("q") == "ok" else None,
        "burner1": journal_flag(rows, "binary_sensor.burner_stage1_command"),
        "burner2": journal_flag(rows, "binary_sensor.burner_stage2_command"),
        "ecs_pump": journal_flag(rows, "binary_sensor.hot_water_pump"),
        "ecs_watts": value(rows, "sensor.chauffe_eau_puissance", 0, 10000, 600),
        "ecs_electric_on": journal_flag(rows, "switch.chauffe_eau"),
        "c_pump": journal_flag(rows, "binary_sensor.zone_c_pump"),
        "shelly_depart": value(rows, "sensor.shellyplusuni_c88a7beb1558_temperature_2", 0, 100, 180),
        "shelly_return": value(rows, "sensor.shellyplusuni_c88a7beb1558_temperature", 0, 100, 180),
        "comfort_deficit": round(sum(x[0] for x in rooms)/len(rooms), 3) if rooms else None,
        "heating_fraction": round(sum(actions)/len(actions), 3) if actions else None,
        "room_count": len(rooms),
    }

def journal_summary(samples, start, end):
    # Only adjacent samples with small gaps are integrated. No extrapolation
    # through outages; transitions and durations are sampled estimates.
    seq = [x for x in samples if start <= x["t"] < end]
    span = max(1, end-start)
    time_valid = 0.
    sums, durations, maxima, minima = {}, {}, {}, {}
    starts = {"burner1":0, "burner2":0, "ecs_pump":0}
    ecs_cycles = []
    ecs_start = None
    keys = ("outdoor","boiler","ecs","departure","cloud","burner1","burner2",
            "ecs_pump","ecs_watts","comfort_deficit","heating_fraction","room_count")
    for row in seq:
        for k in keys:
            v = row.get(k)
            if v is not None:
                maxima[k] = max(v, maxima.get(k, v))
                minima[k] = min(v, minima.get(k, v))
    for a,b in zip(seq, seq[1:]):
        dt_sec = b["t"]-a["t"]
        if not 0 < dt_sec <= 330:
            ecs_start = None
            continue
        time_valid += dt_sec
        for k in keys:
            v,w = a.get(k),b.get(k)
            if v is None or w is None:
                continue
            durations[k] = durations.get(k,0.)+dt_sec
            sums[k] = sums.get(k,0.)+v*dt_sec
            if k in starts and v == 0 and w == 1:
                starts[k] += 1
        p,q = a.get("ecs_pump"), b.get("ecs_pump")
        if p is None or q is None:
            ecs_start = None
        elif p == 0 and q == 1:
            ecs_start = b
        elif p == 1 and q == 0:
            if ecs_start is not None:
                ecs_cycles.append({"minutes":round((b["t"]-ecs_start["t"])/60,1),
                                   "initial_c":ecs_start.get("ecs"),"final_c":b.get("ecs")})
            ecs_start = None
    avg = {k:round(sums[k]/d,3) for k,d in durations.items() if d}
    return {
        "samples":len(seq), "coverage":round(min(100,100*time_valid/span),1),
        "metric_coverage":{k:round(min(100,100*d/span),1) for k,d in durations.items()},
        "mean":avg, "boiler_max_c":maxima.get("boiler"),"ecs_min_c":minima.get("ecs"),
        "ecs_max_c":maxima.get("ecs"),"burner1_starts_observed":starts["burner1"],
        "burner2_starts_observed":starts["burner2"],
        "burner1_minutes_estimated":round(sums["burner1"]/60,2) if "burner1" in sums else None,
        "burner2_minutes_estimated":round(sums["burner2"]/60,2) if "burner2" in sums else None,
        "ecs_pump_minutes_estimated":round(sums["ecs_pump"]/60,2) if "ecs_pump" in sums else None,
        "ecs_electric_kwh_estimated":round(sums["ecs_watts"]/3600000,3) if "ecs_watts" in sums else None,
        "ecs_completed_cycles":ecs_cycles[-30:],
        "ecs_completed_count":len(ecs_cycles),
    }

class SettingsJournal:
    def __init__(self, path):
        self.path = path
        self.data = {"schema":1,"last":{},"events":[],"samples":[],"last_ts":0.}
        self.error = None
        self.replay = {"files":0,"errors":0,"budget_limited":False}
        try:
            saved = json.loads(path.read_text())
            if (saved.get("schema") != 1 or not isinstance(saved.get("last"),dict)
                or not isinstance(saved.get("events"),list) or not isinstance(saved.get("samples"),list)
                or number(saved.get("last_ts")) is None):
                raise ValueError("journal schema")
            self.data = saved
        except FileNotFoundError:
            pass
        except Exception:
            self.error = "journal_unreadable"
            LOG.warning("Journal des réglages illisible; fichier préservé")

    def observe(self, now, rows, source="live"):
        if self.error or now <= self.data["last_ts"]:
            return False
        changed = False
        for eid,(lo,hi) in WATCH_SETTINGS.items():
            v = value(rows,eid,lo,hi)
            if v is None:
                continue
            previous = self.data["last"].get(eid)
            if previous and abs(v-previous["value"]) > 0.0001:
                self.data["events"].append({"entity_id":eid,"old":previous["value"],"new":v,
                    "observed_at":now,"previous_observed_at":previous["t"],"source":source,
                    "uncertain_timing":now-previous["t"]>330,"reports":{}})
                changed = True
            self.data["last"][eid] = {"value":v,"t":now}
        self.data["samples"].append({"t":now,**journal_metrics(rows)})
        self.data["last_ts"] = now
        self.data["events"] = self.data["events"][-1000:]
        # Retain enough time for the longest pre/post comparison (144 h).
        cutoff = now-JOURNAL_DAYS*86400
        if self.data["samples"][0]["t"] < cutoff:
            self.data["samples"] = [s for s in self.data["samples"] if s["t"] >= cutoff]
        return changed

    def backfill(self, root, now):
        if self.error:
            return
        # Read immutable observation archives, newest within bounded disk budget.
        # Group by UTC hour and sort within each hour across multiple boots.
        since = max(now-JOURNAL_DAYS*86400,self.data["last_ts"])
        selected = []
        budget = 64*1024**2
        for p in sorted(root.glob("obs-*.jsonl.gz"),reverse=True):
            if p.stat().st_mtime < since:
                continue
            size = p.stat().st_size
            if size > budget:
                self.replay["budget_limited"] = True
                break
            selected.append(p)
            budget -= size
        groups = {}
        for p in selected:
            groups.setdefault(p.name[:15],[]).append(p)
        for hour in sorted(groups):
            batch = []
            for p in groups[hour]:
                try:
                    with gzip.open(p,"rt",encoding="utf-8") as f:
                        for line in f:
                            row=json.loads(line)
                            t=number(row.get("ts"))
                            if t is not None and since < t <= now and isinstance(row.get("entities"),dict):
                                batch.append((t,row["entities"]))
                    self.replay["files"] += 1
                except (OSError,EOFError,ValueError,UnicodeError):
                    self.replay["errors"] += 1
            for t,rows in sorted(batch,key=lambda x:x[0]):
                self.observe(t,rows,"archive")

    def comparison(self, event, hours, now):
        t=event["observed_at"]
        span=min(hours*3600,max(0,now-t))
        overlaps=[{"entity_id":x["entity_id"],"observed_at":x["observed_at"]}
                  for x in self.data["events"] if x is not event and t-span <= x["observed_at"] <= t+span]
        if span < 60:
            return {"hours":hours,"elapsed_hours":round(span/3600,2),"status":"collecting",
                    "causal":False,"other_changes":overlaps}
        before=journal_summary(self.data["samples"],t-span,t)
        after=journal_summary(self.data["samples"],t,t+span)
        return {"hours":hours,"elapsed_hours":round(span/3600,2),
                "status":"complete_window" if span>=hours*3600 else "collecting",
                "before":before,"after":after,"other_changes":overlaps,
                "comparable_coverage":min(before["coverage"],after["coverage"])>=80,
                "causal":False}

    def checkpoint(self, now):
        if self.error:
            return
        # Freeze elapsed windows while their source data are still retained.
        for e in self.data["events"]:
            if now-e["observed_at"] > JOURNAL_DAYS*86400:
                continue
            for h in JOURNAL_HOURS:
                if str(h) not in e["reports"] and now-e["observed_at"] >= h*3600:
                    e["reports"][str(h)]=self.comparison(e,h,now)
        atomic_json(self.path,self.data)

    def view(self, now):
        latest=[]
        for e in self.data["events"][-5:]:
            item={k:v for k,v in e.items() if k!="reports"}
            item["comparisons"]=[e["reports"].get(str(h)) or self.comparison(e,h,now)
                                 for h in JOURNAL_HOURS]
            latest.append(item)
        return {"event_count":len(self.data["events"]),"latest":latest,
                "sample_count":len(self.data["samples"]),"replay":self.replay,"error":self.error,
                "observational_only":True,"fuel_liters_measured":False}



# Energy observation and counterfactual screening. All inputs are existing
# local cached states. No weather polling, writes, or autonomous control.
ENERGY_METRICS = ("outdoor","comfort","target","solar","ecs_temp","boiler_temp",
                  "heating","ecs_pump","burner","electric_w","ecs_w","fuel_l","ecs_electric_on")
ENERGY_SETTINGS = tuple(e for e in WATCH_SETTINGS if e != "sensor.trial_boiler_band")

def energy_row(now, rows):
    j = journal_metrics(rows)
    targets = []
    for eid,r in rows.items():
        if eid.startswith("climate.") and eid not in EXCLUDE_ROOMS and r.get("q")=="ok":
            a=r.get("a",{})
            t,sp=number(a.get("current_temperature")),number(a.get("temperature"))
            if t is not None and sp is not None and 5<=t<=35 and 5<=sp<=35:
                targets.append(sp)
    settings={eid:value(rows,eid,*WATCH_SETTINGS[eid]) for eid in ENERGY_SETTINGS}
    # A missing readback cannot stand in for a known configuration.
    valid_settings=all(settings.get(k) is not None for k in
        ("sensor.boiler_max_temp","sensor.zone_c_heating_slope","sensor.trial_valve_band",
         "number.hot_water_temp_day","number.hot_water_temp_night"))
    sun=rows.get("sun.sun",{})
    el=number(sun.get("a",{}).get("elevation")) if sun.get("q")=="ok" else None
    cloud=j["cloud"]
    solar=max(0,math.sin(math.radians(el)))*(1-cloud/100) if el is not None and cloud is not None and 0<=cloud<=100 else None
    return {"t":now,"settings":settings if valid_settings else None,
            "outdoor":j["outdoor"],"comfort":j["comfort_deficit"],
            "target":sum(targets)/len(targets) if targets else None,"solar":solar,
            "ecs_temp":j["ecs"],"boiler_temp":j["boiler"],"heating":j["heating_fraction"],
            "ecs_pump":j["ecs_pump"],"burner":j["burner1"],
            "ecs_electric_on":journal_flag(rows,"switch.chauffe_eau"),
            "electric_w":value(rows,"sensor.ecojoko_consommation_temps_reel",0,100000,180),
            "ecs_w":j["ecs_watts"],
            "fuel_l":value(rows,"sensor.fioul_suivi_fin_total",0,1e9,600),
            "fuel_price":value(rows,"input_number.fioul_prix_moyen",0,10)}

def new_energy_hour(hour,settings):
    return {"hour":hour,"settings":settings,"mixed":False,"coverage":0.,
            "sums":{},"seconds":{},"boiler_max":None,"ecs_min":None,"starts":0}

def add_energy_interval(h,a,b,seconds,full_seconds,transition):
    if a["settings"] is None or b["settings"] is None or a["settings"]!=b["settings"] or h["settings"]!=a["settings"]:
        h["mixed"]=True
    h["coverage"]+=seconds
    for k in ENERGY_METRICS:
        v,w=a.get(k),b.get(k)
        if v is None or w is None:
            continue
        if k=="fuel_l":
            # Do not count reset, delivery, implausible jump or missing samples.
            delta=w-v
            if not 0<=delta<=8*full_seconds/3600+0.08:
                continue
            amount=delta*seconds/full_seconds
        elif k in ("electric_w","ecs_w"):
            amount=v*seconds/3600000
        else:
            amount=v*seconds
        h["sums"][k]=h["sums"].get(k,0.)+amount
        h["seconds"][k]=h["seconds"].get(k,0.)+seconds
    for k,source,fn in (("boiler_max","boiler_temp",max),("ecs_min","ecs_temp",min)):
        vals=[v for v in (h[k],a.get(source),b.get(source)) if v is not None]
        h[k]=fn(vals) if vals else None
    if transition and a.get("burner")==0 and b.get("burner")==1:
        h["starts"]+=1

def energy_hour_view(h):
    mean={k:round(v/h["seconds"][k],4) for k,v in h["sums"].items()
          if k not in ("fuel_l","electric_w","ecs_w") and h["seconds"].get(k,0)>0}
    coverage={k:round(min(1,v/3600),4) for k,v in h["seconds"].items()}
    result={"hour":h["hour"],"settings":None if h["mixed"] else h["settings"],
            "coverage":round(min(1,h["coverage"]/3600),4),"metric_coverage":coverage,
            "mean":mean,"boiler_max":h["boiler_max"],"ecs_min":h["ecs_min"],"burner_starts_observed":h["starts"]}
    for out,k in (("fuel_l","fuel_l"),("electric_kwh","electric_w"),("ecs_kwh","ecs_w")):
        result[out]=round(h["sums"][k],5) if k in h["sums"] else None
    return result

def energy_rate(h,key):
    metric={"fuel_l":"fuel_l","electric_kwh":"electric_w","ecs_kwh":"ecs_w"}[key]
    c=h.get("metric_coverage",{}).get(metric,0)
    n=h.get(key)
    return n/c if n is not None and c>=.9 else None

def hour_distance(a,b):
    d=abs(int(a//3600)%24-int(b//3600)%24)
    return min(d,24-d)

def energy_forecast(hours,now,settings,outdoor,history,key):
    if outdoor is None or settings is None:
        return {"estimate":None,"reason":"missing_configuration_or_weather"}
    eligible=[h for h in history if h["hour"]+3600<=now and h["settings"]==settings
              and energy_rate(h,key) is not None and h["mean"].get("outdoor") is not None
              and h["metric_coverage"].get("outdoor",0)>=.8]
    predictions=[]
    for n in range(hours):
        t=now+n*3600
        candidates=[h for h in eligible if hour_distance(t,h["hour"])<=2
                    and abs(h["mean"]["outdoor"]-outdoor)<=3]
        candidates.sort(key=lambda h: abs(h["mean"]["outdoor"]-outdoor)+hour_distance(t,h["hour"]))
        candidates=candidates[:12]
        if len(candidates)<3 or len({h["hour"]//86400 for h in candidates})<2:
            return {"estimate":None,"reason":"insufficient_comparable_hours","matched_forecast_hours":n}
        rates=[energy_rate(h,key) for h in candidates]
        predictions.append(sum(rates)/len(rates))
    return {"estimate":round(sum(predictions),2),"matched_forecast_hours":hours,
            "assumption":"constant_outdoor_temperature_and_unchanged_settings",
            "validated":False}

def energy_compare(history,settings):
    # Screen alternatives changing one readback only. Do not infer causality
    # or propose new unobserved configurations.
    if settings is None:
        return []
    key="sensor.boiler_max_temp"
    current=[h for h in history if h["settings"]==settings]
    alternatives={}
    for h in history:
        other=h["settings"]
        if other is None or other.get(key)==settings.get(key):
            continue
        if {k:v for k,v in other.items() if k!=key}=={k:v for k,v in settings.items() if k!=key}:
            alternatives.setdefault(other.get(key),[]).append(h)
    def comparable(h):
        return (energy_rate(h,"fuel_l") is not None and h["ecs_min"] is not None
                and all(h["mean"].get(k) is not None and h["metric_coverage"].get(k,0)>=.8
                        for k in ("outdoor","solar","target","comfort","ecs_temp")))
    result=[]
    for alt,records in alternatives.items():
        pairs=[]
        available=[h for h in records if comparable(h)]
        for h in current:
            if not comparable(h):
                continue
            matches=[b for b in available if hour_distance(h["hour"],b["hour"])<=2
                and abs(h["mean"]["outdoor"]-b["mean"]["outdoor"])<=2
                and abs(h["mean"]["solar"]-b["mean"]["solar"])<=.2
                and abs(h["mean"]["target"]-b["mean"]["target"])<=.5
                and abs(h["mean"]["ecs_temp"]-b["mean"]["ecs_temp"])<=4]
            if matches:
                b=min(matches,key=lambda x:abs(h["mean"]["outdoor"]-x["mean"]["outdoor"])+hour_distance(h["hour"],x["hour"]))
                pairs.append((h,b))
                available.remove(b)
        item={"parameter":key,"current":settings.get(key),"alternative":alt,"matched_hours":len(pairs),
              "causal":False,"recommendation":None}
        if len(pairs)>=6:
            for idx,label in ((0,"current_observed"),(1,"alternative_observed")):
                arr=[p[idx] for p in pairs]
                item[label]={"fuel_l_per_hour":round(sum(energy_rate(h,"fuel_l") for h in arr)/len(arr),3),
                    "comfort_deficit_c":round(sum(h["mean"]["comfort"] for h in arr)/len(arr),3),
                    "ecs_min_c":min(h["ecs_min"] for h in arr),
                    "boiler_max_c":max((h["boiler_max"] for h in arr if h["boiler_max"] is not None),default=None)}
            item["status"]="observational_comparison_only"
        else:
            item["status"]="insufficient_matched_hours"
        result.append(item)
    return result

class EnergyObserver(SettingsJournal):
    def __init__(self,path):
        self.path=path
        self.error=None
        self.replay={"files":0,"errors":0,"budget_limited":False}
        self.data={"schema":1,"last_ts":0.,"prev":None,"hours":{}}
        try:
            saved=json.loads(path.read_text())
            if saved.get("schema")!=1 or not isinstance(saved.get("hours"),dict) or number(saved.get("last_ts")) is None:
                raise ValueError("energy schema")
            self.data=saved
        except FileNotFoundError:
            pass
        except Exception:
            self.error="energy_unreadable"

    def observe(self,now,rows,source="live"):
        if self.error or now<=self.data["last_ts"]:
            return False
        b=energy_row(now,rows)
        a=self.data["prev"]
        self.data["prev"]=b
        self.data["last_ts"]=now
        if a is not None and 0<now-a["t"]<=330:
            start=a["t"]
            duration=now-start
            while start<now:
                hour=int(start//3600)*3600
                end=min(now,hour+3600)
                h=self.data["hours"].setdefault(str(hour),new_energy_hour(hour,a["settings"]))
                add_energy_interval(h,a,b,end-start,duration,end==now)
                start=end
        cutoff=now-90*86400
        self.data["hours"]={k:v for k,v in self.data["hours"].items() if v["hour"]>=cutoff}
        return True

    def checkpoint(self,now):
        if not self.error:
            atomic_json(self.path,self.data)

    def view(self,now):
        all_hours=[energy_hour_view(h) for h in self.data["hours"].values() if h["hour"]+3600<=now]
        all_hours.sort(key=lambda h:h["hour"])
        prev=self.data["prev"] or {}
        settings,outdoor=prev.get("settings"),prev.get("outdoor")
        end=int(now//3600)*3600
        balances={}
        for n in (6,24,72):
            arr=[h for h in all_hours if end-n*3600<=h["hour"]<end]
            out={"window_end":end,"hours":n,"observed_hours":len(arr)}
            for k,m in (("fuel_l","fuel_l"),("electric_kwh","electric_w"),("ecs_kwh","ecs_w")):
                vals=[h[k] for h in arr if h[k] is not None]
                out[k]=round(sum(vals),3) if vals else None
                out[k+"_coverage"]=round(sum(h["metric_coverage"].get(m,0) for h in arr)/n,3)
            if out["fuel_l"] is not None and prev.get("fuel_price") is not None:
                out["fuel_cost_estimated_eur"]=round(out["fuel_l"]*prev["fuel_price"],2)
            balances[str(n)]=out
        predictions={str(h):{k:energy_forecast(h,end,settings,outdoor,all_hours,k)
                              for k in ("fuel_l","electric_kwh","ecs_kwh")} for h in (6,24,72)}
        # Retrospective, time-ordered one-hour validation versus recent mean.
        scores={}
        for key in ("fuel_l","electric_kwh","ecs_kwh"):
            errors=[]; baseline=[]
            for h in all_hours[-168:]:
                actual=energy_rate(h,key)
                if actual is None or h["settings"] is None:
                    continue
                older=[x for x in all_hours if x["hour"]<h["hour"]]
                # Use last observed outdoor temperature, not future realized weather.
                if not older or older[-1]["hour"]!=h["hour"]-3600:
                    continue
                pred=energy_forecast(1,h["hour"],h["settings"],older[-1]["mean"].get("outdoor"),older,key)["estimate"]
                ref=[energy_rate(x,key) for x in older[-24:] if energy_rate(x,key) is not None]
                if pred is not None and len(ref)>=6:
                    errors.append(abs(actual-pred))
                    baseline.append(abs(actual-sum(ref)/len(ref)))
            scores[key]={"paired_hours":len(errors),"mae":round(sum(errors)/len(errors),3) if errors else None,
                "baseline_mae":round(sum(baseline)/len(baseline),3) if baseline else None,"validated":False}
        return {"hour_records":len(all_hours),"balances":balances,"conditional_forecasts":predictions,
                "one_hour_backtest":scores,"alternatives":energy_compare(all_hours,settings),
                "replay":self.replay,"error":self.error,"control":False,
                "fuel_source":"existing_burner_runtime_estimate_not_meter",
                "electric_source":"sampled_whole_home_power_not_heating_only",
                "ecs_electric_source":"sampled_ecs_power","weather_forecast_used":False}



# Experimental adviser, no service calls. Only compare measured configurations.
EXPERIMENT_PARAMS = ("sensor.zone_c_heating_slope","sensor.boiler_max_temp","sensor.trial_valve_band")
EXPERIMENT_REQUIRED = ("sensor.boiler_max_temp","sensor.zone_c_heating_slope","sensor.trial_valve_band",
                       "number.hot_water_temp_day","number.hot_water_temp_night")
def experiment_view(energy, knowledge, now, predictions, rows):
    result={"control":False,"causal":False,"stage":"awaiting_maintenance_marker",
            "baseline_hours":0,"pairs":[],"validated_rooms":0,"recommendation":None,
            "next_action":"Après entretien terminé, enregistrer un événement Maintenance chaudière.",
            "criteria":{"baseline_hours":24,"matched_hours":12,"distinct_days_per_setting":3,
                        "minimum_fuel_saving_fraction":0.05,"max_extra_mean_deficit_c":0.1,
                        "max_hour_mean_deficit_c":0.5,"scope":"chauffage seul; fioul estimé; revue humaine obligatoire"}}
    result["validated_rooms"]=sum(bool(p.get("validated")) for p in predictions.values())
    if energy.error:
        result["stage"]="data_error"
        result["next_action"]="Vérifier l'observation énergétique."
        return result
    marks=[timestamp(e.get("at")) for e in (knowledge or {}).get("events",[])
           if e.get("category")=="maintenance"]
    marks=[t for t in marks if t is not None and t<=now]
    if not marks:
        return result
    since=max(marks)
    result["maintenance_at"]=dt.datetime.fromtimestamp(since,dt.timezone.utc).isoformat()
    settings=(energy.data.get("prev") or {}).get("settings")
    result["current_settings"]=settings
    if not settings or any(settings.get(k) is None for k in EXPERIMENT_REQUIRED):
        result["stage"]="missing_settings"
        result["next_action"]="Attendre des lectures valides des réglages."
        return result
    def eligible(h):
        m=h["mean"]; cov=h["metric_coverage"]
        keys=("outdoor","solar","target","comfort","ecs_pump","ecs_electric_on")
        return (h["settings"] is not None and h["coverage"]>=.95 and energy_rate(h,"fuel_l") is not None
                and all(m.get(k) is not None and cov.get(k,0)>=.95 for k in keys)
                and m["ecs_pump"]==0 and m["ecs_electric_on"]==0)
    hours=[energy_hour_view(h) for h in energy.data["hours"].values()
           if h["hour"]>=since and h["hour"]+3600<=now]
    hours=sorted((h for h in hours if eligible(h)),key=lambda h:h["hour"])
    current=[h for h in hours if h["settings"]==settings]
    result["baseline_hours"]=len(current)
    result["eligible_hours"]=len(hours)
    result["stage"]="collecting_reference" if len(current)<24 else "ready_for_manual_trial"
    result["next_action"]=("Maintenir les réglages; collecter 24 heures admissibles hors recharge ECS."
        if len(current)<24 else "Essai manuel d'un seul paramètre après accord; Wilo en priorité lorsque télémétrie disponible.")
    # Do not conflate historical missing settings with equality; require every setting known
    # except explicitly unverified readbacks, whose equality is still checked.
    for param in EXPERIMENT_PARAMS:
        groups={}
        for h in hours:
            other=h["settings"]
            if any(other.get(k) is None for k in EXPERIMENT_REQUIRED) or other.get(param)==settings.get(param):
                continue
            if {k:v for k,v in other.items() if k!=param}!={k:v for k,v in settings.items() if k!=param}:
                continue
            groups.setdefault(other[param],[]).append(h)
        for alt,arr in groups.items():
            pairs=[]
            available=list(arr)
            for h in current:
                m=h["mean"]
                possible=[b for b in available if hour_distance(h["hour"],b["hour"])<=1
                          and abs(m["outdoor"]-b["mean"]["outdoor"])<=1
                          and abs(m["solar"]-b["mean"]["solar"])<=.1
                          and abs(m["target"]-b["mean"]["target"])<=.3]
                if possible:
                    b=min(possible,key=lambda b:abs(m["outdoor"]-b["mean"]["outdoor"])+hour_distance(h["hour"],b["hour"]))
                    pairs.append((h,b));available.remove(b)
            item={"parameter":param,"current":settings[param],"alternative":alt,
                  "matched_hours":len(pairs),"status":"insufficient_evidence","causal":False}
            if pairs:
                for i,k in enumerate(("current","alternative")):
                    ar=[p[i] for p in pairs]
                    item[k+"_days"]=len({h["hour"]//86400 for h in ar})
                    item[k+"_fuel_l_h"]=round(sum(energy_rate(h,"fuel_l") for h in ar)/len(ar),3)
                    item[k+"_deficit_c"]=round(sum(h["mean"]["comfort"] for h in ar)/len(ar),3)
                    item[k+"_worst_hour_deficit_c"]=max(h["mean"]["comfort"] for h in ar)
                base=item["current_fuel_l_h"]
                item["fuel_saving_fraction"]=round((base-item["alternative_fuel_l_h"])/base,4) if base>0 else None
                if len(pairs)>=12 and min(item["current_days"],item["alternative_days"])>=3:
                    if (item["alternative_deficit_c"]-item["current_deficit_c"]>.1
                        or item["alternative_worst_hour_deficit_c"]>.5):
                        item["status"]="comfort_gate_failed"
                    elif item["fuel_saving_fraction"] is not None and item["fuel_saving_fraction"]>=.05:
                        item["status"]="candidate_for_human_review"
                    else:
                        item["status"]="saving_not_demonstrated"
            result["pairs"].append(item)
    # Only nominate a measured candidate for review, never authorize or apply it.
    candidates=[p for p in result["pairs"] if p["status"]=="candidate_for_human_review"]
    if candidates and len(current)>=24:
        result["stage"]="candidate_review"
        result["recommendation"]=max(candidates,key=lambda p:p["fuel_saving_fraction"])
        result["next_action"]="Examiner le résultat et répéter l'essai inverse avant toute validation."
    return result



# Autonomous local diagnosis, independent of experiment readiness.
# Findings are measured observations, hypotheses, and proposed manual checks,
# never equipment commands. The thresholds below are screening heuristics.
def diagnostic_view(journal, now, rows, predictions, shadow_preds):
    result={"control":False,"causal":False,"window_hours":24,"findings":[],
            "next_action":None,"status":"ok","generated_at":dt.datetime.fromtimestamp(now,dt.timezone.utc).isoformat(),
            "fuel_source":"burner command; not verified flame or metered liters"}
    if journal.error:
        result["status"]="data_error"
        return result
    seq=[s for s in journal.data["samples"] if now-86400<=s["t"]<=now]
    findings=result["findings"]
    def finding(code,priority,title,evidence,hypothesis,action,limit):
        findings.append({"id":code,"priority":priority,"title":title,"evidence":evidence,
                         "hypothesis":hypothesis,"next_action":action,"limitations":limit})
    # Only minute-resolution adjacent samples, no fabricated transitions across gaps.
    coverage=0.
    cycles=[]
    active=None
    rates={k:{"seconds":0.,"delta":0.,"segments":0,"unknown_electric_seconds":0.}
           for k in ("primary_35_45","primary_48_50","electric_50_55")}
    deltas=[]
    for a,b in zip(seq,seq[1:]):
        sec=b["t"]-a["t"]
        if not 0<sec<=95:
            active=None
            continue
        coverage+=sec
        p,q=a.get("burner1"),b.get("burner1")
        if p==0 and q==1:
            active={"start":b["t"],"flags":[b.get("ecs_pump")]}
        elif p==1 and q==1 and active is not None:
            active["flags"].append(b.get("ecs_pump"))
        elif p==1 and q==0:
            if active is not None:
                flags=set(active["flags"])
                cycles.append({"minutes":(b["t"]-active["start"])/60,
                               "context":"ecs" if flags=={1} else "no_ecs" if flags=={0} else "mixed_or_unknown"})
            active=None
        elif p is None or q is None or p==0:
            active=None
        x,y=a.get("ecs"),b.get("ecs")
        if x is not None and y is not None and -.5<= (y-x)*60/sec <=2:
            mid=(x+y)/2
            both_pump=a.get("ecs_pump")==b.get("ecs_pump")==1
            both_off=a.get("ecs_pump")==b.get("ecs_pump")==0
            watts=[a.get("ecs_watts"),b.get("ecs_watts")]
            electric=all(w is not None and w>=1000 for w in watts)
            explicit_on=1 in (a.get("ecs_electric_on"),b.get("ecs_electric_on"))
            known_off=all(w is not None and w<100 for w in watts) or a.get("ecs_electric_on")==b.get("ecs_electric_on")==0
            k=None
            if both_pump and not electric and not explicit_on:
                if 35<=x<=45 and 35<=y<=45: k="primary_35_45"
                elif 48<=x<=50 and 48<=y<=50: k="primary_48_50"
            elif both_off and electric and 50<=x<=55 and 50<=y<=55:
                k="electric_50_55"
            if k:
                r=rates[k]
                r["seconds"]+=sec
                r["delta"]+=y-x
                r["segments"]+=1
                if k.startswith("primary") and not known_off:
                    r["unknown_electric_seconds"]+=sec
        if a["t"]>=now-3600 and a.get("c_pump")==1 and a.get("ecs_pump")==0:
            dep,ret=a.get("shelly_depart"),a.get("shelly_return")
            if dep is not None and ret is not None and 0<=dep-ret<=35:
                deltas.append((dep-ret,sec))
    result["minute_coverage_fraction"]=round(min(1,coverage/86400),3)
    result["cycles"]={}
    for k in ("ecs","no_ecs","mixed_or_unknown"):
        ar=[c["minutes"] for c in cycles if c["context"]==k]
        result["cycles"][k]={"count":len(ar),"mean_minutes":round(sum(ar)/len(ar),2) if ar else None,
                             "short_le_4min":sum(v<=4 for v in ar)}
    short=sum(c["minutes"]<=4 for c in cycles)
    if len(cycles)>=8 and short/len(cycles)>=.4:
        finding("burner_short_cycles",2,"Cycles de commande brûleur courts",
                {"complete_sampled_cycles":len(cycles),"short_le_4min":short,"by_ecs_context":result["cycles"]},
                "La faible durée peut refléter un excès de puissance instantanée, une demande intermittente ou une limite d'échange.",
                "Comparer les cycles en ECS et hors ECS après entretien; ne pas modifier la temporisation sur ce seul constat.",
                "Échantillonnage minute, transitions approximatives; commande de brûleur et non flamme. Un cycle court n'établit pas une perte de rendement.")
    result["ecs_rates"]={}
    for k,r in rates.items():
        result["ecs_rates"][k]={"minutes":round(r["seconds"]/60,1),
            "c_per_hour":round(r["delta"]*3600/r["seconds"],2) if r["seconds"]>=600 else None,
            "unknown_electric_minutes":round(r["unknown_electric_seconds"]/60,1)}
    low=result["ecs_rates"]["primary_35_45"]["c_per_hour"]
    high=result["ecs_rates"]["primary_48_50"]["c_per_hour"]
    if low is not None and high is not None and low>0 and 0<=high<=low*.65:
        finding("ecs_transfer_slowdown",1,"Ralentissement de la recharge ECS en fin de chauffe",
                result["ecs_rates"],
                "Écart de température primaire/ballon décroissant, débit primaire faible, vanne ou échangeur entartré: hypothèses concurrentes.",
                "Relever départ et retour du serpentin vers 35, 45 et 50 °C en charge; comparer ensuite avec la phase électrique.",
                "Vitesse au niveau de la sonde, pas puissance totale du ballon. Puisages, stratification et absence de mesure primaire limitent le diagnostic. Résistance parfois non confirmée arrêtée.")
    valid_sec=sum(t for _,t in deltas)
    if valid_sec>=1800:
        mean=sum(v*t for v,t in deltas)/valid_sec
        result["hydraulic"]={"mean_delta_c":round(mean,2),"observed_minutes":round(valid_sec/60,1)}
        if mean<4:
            finding("hydraulic_low_delta",3,"Faible écart départ-retour circuit C",
                    result["hydraulic"],
                    "Débit élevé relativement à la charge ou faible demande thermique; un débit excessif n'est pas démontré.",
                    "Attendre la télémétrie Wilo puis comparer deux réglages à demande comparable.",
                    "Sans débit mesuré, impossible de calculer la puissance thermique ou de chiffrer un gain.")
    else:
        result["hydraulic"]={"observed_minutes":round(valid_sec/60,1),"mean_delta_c":None}
    # Explicitly explain model input blockers instead of a silent empty prediction.
    blockers=[]
    for eid,lo,hi in (("sensor.ext_temp",-40,55),("sensor.zone_c_departure_temp",0,100)):
        if value(rows,eid,lo,hi,1800) is None:
            blockers.append({"entity_id":eid,"quality":rows.get(eid,{}).get("q"),"age_seconds":rows.get(eid,{}).get("age")})
    for eid in ("binary_sensor.zone_c_pump","binary_sensor.hot_water_pump"):
        rr=rows.get(eid,{})
        if rr.get("q")!="ok" or rr.get("s") not in ("on","off") or rr.get("age") is None or rr["age"]>1800:
            blockers.append({"entity_id":eid,"quality":rr.get("q"),"age_seconds":rr.get("age")})
    result["advanced_model"]={"predictions":len(shadow_preds),"input_blockers":blockers}
    if not shadow_preds and blockers:
        finding("advanced_model_inputs",1,"Modèle thermique avancé bloqué par ses entrées",
                result["advanced_model"],
                "Les états stables peuvent ne pas être rafraîchis par MQTT; leur ancienneté ne prouve pas une panne physique.",
                "Vérifier le heartbeat de la passerelle et la sémantique de last_reported; conserver les contrôles de fraîcheur.",
                "Ne pas remplacer une mesure absente par zéro ni considérer un état ancien comme frais.")
    evaluated=[p for p in predictions.values() if p.get("samples",0)>=30 and p.get("mae") is not None and p.get("baseline_mae") is not None]
    result["prediction_score"]={"rooms_evaluated":len(evaluated),
        "better_than_constant":sum(p["mae"]<p["baseline_mae"] for p in evaluated)}
    if len(evaluated)>=4 and result["prediction_score"]["better_than_constant"]<len(evaluated)*.7:
        finding("prediction_skill",3,"Prévisions encore proches du modèle constant",
                result["prediction_score"],
                "Le modèle linéaire de 30 minutes ne distingue pas encore suffisamment les effets de commande et l'inertie.",
                "Évaluer un modèle dynamique à plusieurs horizons sur les mêmes observations, avant simulation des réglages.",
                "Aucun scénario contrefactuel fiable ni économie prédite à ce stade.")
    findings.sort(key=lambda f:(f["priority"],f["id"]))
    result["next_action"]=findings[0]["next_action"] if findings else "Poursuivre les observations; aucune anomalie confirmée par ces règles."
    return result



# Historical learning is an isolated candidate, never a replacement of live models.
REPLAY_DAYS=14
REPLAY_BYTES=128*1024**2
REPLAY_LIMIT=20000
REPLAY_CORE=("sensor.ext_temp","sensor.zone_c_departure_temp","sensor.boiler_temp",
             "binary_sensor.zone_c_pump","binary_sensor.hot_water_pump")
def replay_input(rows,now,allow_inferred):
    # Do not alter original archive records, or override an explicit invalid proof.
    out=dict(rows)
    if DIEMATIC_PROOF in rows:
        return out,False
    # Before the new heartbeat, a recently changing sibling is circumstantial
    # evidence of a live shared Modbus link, not proof of every stable value.
    # Keep these candidates separate and test against subsequent confirmed data.
    recent=sum(value(rows,k,-40,120,300) is not None for k in
               ("sensor.zone_c_departure_temp","sensor.boiler_temp","sensor.ext_temp"))
    inferred=False
    for k in REPLAY_CORE:
        r=rows.get(k)
        if not r or r.get("q")!="ok":
            continue
        age=number(r.get("age"))
        if age is None or age< -5 or age>1800:
            rr=dict(r)
            if allow_inferred and recent>=2 and age is not None and 0<=age<=86400:
                rr["age"]=0
                rr["freshness_source"]="historical_corroboration_not_proof"
                inferred=True
            else:
                rr["q"]="old_report"
            out[k]=rr
    return out,inferred

def replay_summary(model):
    return {"evaluations":sum(m["n"] for m in model.rooms.values()),
            "rooms":sum(m["n"]>0 for m in model.rooms.values()),
            "room_scores":{k:{"n":m["n"],"mae":round(m["ae"]/m["n"],3),
                 "baseline_mae":round(m["baseline_ae"]/m["n"],3)}
                 for k,m in model.rooms.items() if m["n"]}}


# Direct long-horizon forecasts: only information available at issue time.
# No recursive extrapolation, future temperatures, or assumed future actuator commands.
LONG_HOURS=(1,3,6)
LONG_WIDTH=19
LONG_STRIDE=1800
LONG_GAP=180
LONG_LIMIT={1:3.,3:5.,6:8.}
LONG_SETTINGS=("sensor.zone_c_heating_slope","sensor.boiler_max_temp",
               "sensor.trial_valve_band","number.hot_water_temp_day","number.hot_water_temp_night")

class LongHorizon:
    """Per-room direct models, evaluated before updating on their actual outcomes.
    Anchors every 30 min; overlapping windows are explicitly not independent trials.
    Ordinary thermostat schedule changes are allowed; known physical setting changes
    invalidate pending comparisons. Persist only learned weights and scores, not pending forecasts.
    """
    def __init__(self,saved=None):
        self.rooms=saved if isinstance(saved,dict) else {}
        self.pending={}
        self.trends={}
        self.last=None
        self.settings={}
        self.last_anchor=None
    def reset_pending(self):
        self.pending.clear()
        self.trends.clear()
        self.last_anchor=None
        self.last=None
    def observe(self,now,rows,profiles,base=None):
        if self.last is not None and not 0<now-self.last<=LONG_GAP:
            self.reset_pending()
        self.last=now
        settings={k:rows[k]["s"] for k in LONG_SETTINGS if k in rows and rows[k].get("q")=="ok"
                  and number(rows[k].get("s")) is not None}
        if any(k in self.settings and self.settings[k]!=v for k,v in settings.items()):
            self.reset_pending()
            self.last=now
        self.settings.update(settings)
        base=features(rows) if base is None else base
        # Forecast issuance needs the thermal inputs; a later outcome needs only
        # the measured room temperature, not future outdoor or pump observations.
        adv=thermal.thermal_features(rows,base,profiles)
        sun=thermal.solar_context(rows)
        day_phase=2*math.pi*(now%86400)/86400
        day=dt.datetime.fromtimestamp(now,dt.timezone.utc).weekday()
        elev=sun.get("elevation")
        cloud=sun.get("cloud_coverage")
        sunlight=max(0.,math.sin(math.radians(elev)))*(1-cloud/100) if elev is not None and cloud is not None else 0.
        sun_known=float(elev is not None and cloud is not None)
        issue=self.last_anchor is None or now-self.last_anchor>=LONG_STRIDE-1
        if issue:self.last_anchor=now
        result={}
        for eid,profile in profiles.items():
            rr=rows.get(eid,{})
            t=number(rr.get("a",{}).get("current_temperature"))
            valid=rr.get("q")=="ok" and t is not None and 5<=t<=35
            if not valid:
                self.pending.pop(eid,None)
                self.trends.pop(eid,None)
                continue
            trend=self.trends.setdefault(eid,[])
            if trend and abs(t-trend[-1][1])>1.5:
                self.pending.pop(eid,None)
                trend.clear()
            trend.append((now,t))
            while len(trend)>1 and trend[1][0]<=now-1800:
                trend.pop(0)
            past=trend[0]
            has_trend=1200<=now-past[0]<=2100
            rate=max(-2.,min(2.,(t-past[1])*1800/(now-past[0])))/2 if has_trend else 0.
            sig=thermal.signature(profile)
            room=self.rooms.get(eid)
            if not room or room.get("signature")!=sig:
                room=self.rooms[eid]={"signature":sig,"horizons":{}}
                self.pending.pop(eid,None)
            pending=self.pending.setdefault(eid,[])
            # Score predictions made strictly in the past, then train.  A current
            # model prediction never overwrites an existing forecast at its origin.
            remain=[]
            for p in pending:
                h=p["h"]
                age=now-p["t"]
                if age<h*3600:
                    remain.append(p)
                    continue
                if age>h*3600+LONG_GAP: continue
                m=room["horizons"][str(h)]
                y=t-p["temp"]
                if abs(y)>LONG_LIMIT[h]: continue
                err=y-p["delta"]
                m["n"]+=1
                m["ae"]+=abs(err)
                m["baseline_ae"]+=abs(y)
                m["bias"]+=err
                m["trend_ae"]+=abs(y-p["trend_delta"])
                if p["target"] is not None:
                    m["comfort_n"]+=1
                    m["comfort_ae"]+=abs(max(0,p["target"]-t)-max(0,p["target"]-p["temp"]-p["delta"]))
                # Non-overlapping origins separately quantify independent time windows
                # within one room; not claimed to be independent weather trials.
                if m["last_independent"] is None or p["t"]-m["last_independent"]>=h*3600:
                    m["independent_n"]+=1
                    m["independent_ae"]+=abs(err)
                    m["independent_baseline_ae"]+=abs(y)
                    m["last_independent"]=p["t"]
                norm=.5+sum(z*z for z in p["x"])
                m["w"]=[max(-8.,min(8.,w+.22*err*z/norm)) for w,z in zip(m["w"],p["x"])]
            self.pending[eid]=remain
            if eid not in base:
                continue
            bt,target,bx=base[eid]
            if abs(bt-t)>.1:
                continue
            v=adv.get(eid)
            # Optional physical terms have explicit availability flags. They never
            # silently substitute a guessed measured solar gain or radiator output.
            optional=[v[2][i] for i in (2,3,7,8,9)] if v else [0.]*5
            x=list(bx)+[rate,float(has_trend),math.sin(day_phase),math.cos(day_phase),
                        float(day>=5),sunlight,sun_known]+optional+[float(v is not None)]
            if len(x)!=LONG_WIDTH: raise ValueError("long forecast feature width")
            out={}
            for h in LONG_HOURS:
                key=str(h)
                m=room["horizons"].setdefault(key,{"w":[0.]*LONG_WIDTH,"n":0,"ae":0.,"baseline_ae":0.,
                    "trend_ae":0.,"bias":0.,"comfort_n":0,"comfort_ae":0.,
                    "independent_n":0,"independent_ae":0.,"independent_baseline_ae":0.,"last_independent":None,
                    "historical_n":0})
                delta=max(-LONG_LIMIT[h],min(LONG_LIMIT[h],sum(w*z for w,z in zip(m["w"],x))))
                trend_delta=max(-LONG_LIMIT[h],min(LONG_LIMIT[h],rate*4*h)) if has_trend else 0.
                if issue:
                    self.pending[eid].append({"h":h,"t":now,"temp":t,"target":target,"x":x,
                                              "delta":delta,"trend_delta":trend_delta})
                n=m["n"]; independent=m["independent_n"]
                out[key]={"prediction_c":round(t+delta,2),"delta_c":round(delta,2),
                          "samples":n,"historical_samples":m.get("historical_n",0),
                          "mae":round(m["ae"]/n,3) if n else None,
                          "baseline_mae":round(m["baseline_ae"]/n,3) if n else None,
                          "trend_baseline_mae":round(m["trend_ae"]/n,3) if n else None,
                          "bias_actual_minus_predicted":round(m["bias"]/n,3) if n else None,
                          "nonoverlapping_samples":independent,
                          "nonoverlapping_mae":round(m["independent_ae"]/independent,3) if independent else None,
                          "nonoverlapping_baseline_mae":round(m["independent_baseline_ae"]/independent,3) if independent else None,
                          "trained":n+m.get("historical_n",0)>=5,"validated":False}
            result[eid]={"temperature":round(t,2),"target_now":target,"horizons":out,
                         "condition":"current observations and learned time patterns; not a future schedule or weather simulation"}
        return result

    def summary(self):
        out={}
        for h in LONG_HOURS:
            ms=[r["horizons"][str(h)] for r in self.rooms.values() if str(h) in r["horizons"]]
            n=sum(m["n"] for m in ms)
            independent=sum(m["independent_n"] for m in ms)
            out[str(h)]={"evaluations":n,"nonoverlapping_room_windows":independent,
                        "rooms_scored":sum(m["n"]>0 for m in ms),
                        "rooms_better_than_constant":sum(m["n"]>0 and m["ae"]<m["baseline_ae"] for m in ms),
                        "mae":round(sum(m["ae"] for m in ms)/n,3) if n else None,
                        "baseline_mae":round(sum(m["baseline_ae"] for m in ms)/n,3) if n else None,
                        "trend_baseline_mae":round(sum(m["trend_ae"] for m in ms)/n,3) if n else None,
                        "nonoverlapping_mae":round(sum(m["independent_ae"] for m in ms)/independent,3) if independent else None,
                        "nonoverlapping_baseline_mae":round(sum(m["independent_baseline_ae"] for m in ms)/independent,3) if independent else None}
        return out

def seed_long(rooms):
    # Historical weights carry forward, historical prediction errors do not.
    out={}
    for eid,r in rooms.items():
        hs={}
        for h,m in r["horizons"].items():
            if h not in ("1","3","6") or len(m.get("w",[]))!=LONG_WIDTH or m["n"]<5:continue
            hs[h]={"w":list(m["w"]),"historical_n":m["n"],"n":0,"ae":0.,"baseline_ae":0.,
                   "trend_ae":0.,"bias":0.,"comfort_n":0,"comfort_ae":0.,
                   "independent_n":0,"independent_ae":0.,"independent_baseline_ae":0.,"last_independent":None}
        if hs:out[eid]={"signature":r["signature"],"horizons":hs}
    return out

def load_long_live(root):
    path=root/"long_horizon_live.json"
    try:
        d=json.loads(path.read_text())
        if d.get("schema")==1 and d.get("models"):
            return {k:LongHorizon(v) for k,v in d["models"].items()}
    except (OSError,ValueError,TypeError,KeyError):pass
    try:
        d=json.loads((root/"history_replay.json").read_text())
        models={k:LongHorizon(seed_long(v["long_horizon"])) for k,v in d["models"].items()
                if k in ("archive_inferred","recorder_inferred") and "long_horizon" in v}
        models["live_only"]=LongHorizon()
        return models
    except (OSError,ValueError,TypeError,KeyError):
        return {"live_only":LongHorizon()}


class ReplayCandidate:
    def __init__(self,profiles):
        self.base=Learner()
        self.thermal=thermal.Shadow()
        self.solar=thermal.Shadow()
        self.long_horizon=LongHorizon()
        self.profiles=profiles
        self.base_profiles={k:{a:b for a,b in p.items() if a not in ("solar_surfaces","solar_cover_memory")} for k,p in profiles.items()}
        self.solar_profiles={k:p for k,p in profiles.items() if p.get("solar_surfaces")}
        self.first=None
        self.last=None
        self.samples=0
        self.inferred=0
        self.settings=None
    def observe(self,t,rows,allow_inferred):
        if self.last is not None and t<=self.last:
            return
        rows,inferred=replay_input(rows,t,allow_inferred)
        settings=tuple(rows.get(k,{}).get("s") for k in WATCH_SETTINGS)
        if self.settings!=settings:
            for m in (self.base,self.thermal,self.solar):
                m.reset_pending()
        self.settings=settings
        self.first=t if self.first is None else self.first
        self.last=t
        self.samples+=1
        self.inferred+=int(inferred)
        p=self.base.observe(t,rows)
        f=features(rows)
        q=self.thermal.observe(t,rows,f,self.base_profiles,p)
        self.solar.observe(t,rows,f,self.solar_profiles,q)
        self.long_horizon.observe(t,rows,self.profiles,f)
    def report(self):
        return {"snapshots":self.samples,"inferred_snapshots":self.inferred,
                "first":dt.datetime.fromtimestamp(self.first,dt.timezone.utc).isoformat() if self.first is not None else None,
                "last":dt.datetime.fromtimestamp(self.last,dt.timezone.utc).isoformat() if self.last is not None else None,
                "base":replay_summary(self.base),"thermal":replay_summary(self.thermal),"solar":replay_summary(self.solar),
                "long_horizon":self.long_horizon.summary()}
    def weights(self):
        return {"base":self.base.rooms,"thermal":self.thermal.rooms,"solar":self.solar.rooms,
                "long_horizon":self.long_horizon.rooms}

def replay_entity_ids(profiles):
    ids=set(REPLAY_CORE)|set(WATCH_SETTINGS)|{DIEMATIC_PROOF,"sun.sun","weather.forecast_maison"}
    for room,p in profiles.items():
        ids.add(room)
        for field in ("neighbors","air_conditioners","covers","solar_cover_memory"):
            ids.update(p.get(field,[]))
        if p.get("attic"): ids.add(p["attic"])
        for surf in p.get("solar_surfaces",[]):
            if surf.get("cover"): ids.add(surf["cover"])
    return sorted(ids)

def history_batch(start,end,ids):
    # Query only the local HA recorder; no direct integration or external calls.
    from urllib.parse import urlencode,quote
    a=dt.datetime.fromtimestamp(start,dt.timezone.utc).isoformat()
    b=dt.datetime.fromtimestamp(end,dt.timezone.utc).isoformat()
    url="http://supervisor/core/api/history/period/"+quote(a,safe="")+ "?" +urlencode({
         "end_time":b,"filter_entity_id":",".join(ids)})
    req=urllib.request.Request(url,headers={"Authorization":"Bearer "+os.environ["SUPERVISOR_TOKEN"]},method="GET")
    with urllib.request.urlopen(req,timeout=35) as resp:
        raw=resp.read(24*1024**2+1)
    if len(raw)>24*1024**2:
        raise ValueError("historical response exceeds budget")
    data=json.loads(raw)
    if not isinstance(data,list):
        raise ValueError("historical response not a list")
    events=[]
    for group in data:
        if not isinstance(group,list): continue
        for event in group:
            if not isinstance(event,dict) or event.get("entity_id") not in ids:
                continue
            t=timestamp(event.get("last_updated") or event.get("last_changed"))
            if t is not None and t<end:
                events.append((t,event))
    events.sort(key=lambda x:x[0])
    return events

def history_snapshots(events,start,end):
    # Reconstruct only forward from a past state, never interpolate future
    # temperatures. Discard synthetic initial freshness at query boundaries.
    latest={}
    pos=0
    for t in range(int(math.ceil(start/120)*120),int(end),120):
        while pos<len(events) and events[pos][0]<=t:
            stamp,event=events[pos]
            if stamp<=start+1:
                event=dict(event)
                # HA may supply a state at the boundary with synthetic timestamp.
                changed=timestamp(event.get("last_changed"))
                old=min(stamp,changed) if changed is not None and changed<start-1 else start-1801
                event["last_reported"]=dt.datetime.fromtimestamp(old,dt.timezone.utc).isoformat()
            latest[event["entity_id"]]=event
            pos+=1
        yield t,clean(list(latest.values()),t)

def historical_worker(root,profiles,cutoff):
    candidates={k:ReplayCandidate(profiles) for k in ("archive_strict","archive_inferred","recorder_inferred")}
    report={"status":"running","control":False,"sources":{},"archive_files":0,
            "archive_errors":0,"recorder_days":0,"recorder_errors":0,"budget_limited":False,
            "scope":"historical candidates only; inferred data unverified; live models unchanged",
            "profile_assumption":"current room profiles applied retrospectively"}
    try:
        # Process closed hour files, chronological merge of boots within each hour.
        closed=int(cutoff//3600)*3600
        groups={}
        budget=REPLAY_BYTES
        for p in sorted(root.glob("obs-*.jsonl.gz"),reverse=True):
            try:
                hour=dt.datetime.strptime(p.name[4:15],"%Y%m%d-%H").replace(tzinfo=dt.timezone.utc).timestamp()
                if not closed-REPLAY_DAYS*86400<=hour<closed: continue
                size=p.stat().st_size
                if size>budget:
                    report["budget_limited"]=True
                    break
                budget-=size
                groups.setdefault(hour,[]).append(p)
            except (ValueError,OSError):
                report["archive_errors"]+=1
        ids=set(replay_entity_ids(profiles))
        for hour,paths in sorted(groups.items()):
            batch=[]
            for p in paths:
                try:
                    with gzip.open(p,"rt",encoding="utf-8") as f:
                        for line in f:
                            row=json.loads(line)
                            t=number(row.get("ts"))
                            if t is not None and hour<=t<hour+3600 and isinstance(row.get("entities"),dict):
                                batch.append((t,{k:v for k,v in row["entities"].items() if k in ids}))
                    report["archive_files"]+=1
                except (OSError,EOFError,ValueError,UnicodeError):
                    report["archive_errors"]+=1
            for t,rows in sorted(batch,key=lambda x:x[0]):
                for key,allow in (("archive_strict",False),("archive_inferred",True)):
                    candidates[key].observe(t,rows,allow)
            if candidates["archive_strict"].samples>=REPLAY_LIMIT:
                report["budget_limited"]=True
                break
            time.sleep(.03)
        report["sources"]={k:v.report() for k,v in candidates.items()}
        update_status(history_replay=dict(report))
        # Recorder history only before earliest replayed archive, so no overlap
        # with those snapshots. Bounded 24h batches and a separate candidate.
        first=candidates["archive_strict"].first
        end=int(first if first is not None else closed)
        start=max(end-REPLAY_DAYS*86400,int(cutoff)-REPLAY_DAYS*86400)
        for a in range(start,end,86400):
            b=min(a+86400,end)
            try:
                events=history_batch(a,b,sorted(ids))
                for t,rows in history_snapshots(events,a,b):
                    candidates["recorder_inferred"].observe(t,rows,True)
                report["recorder_days"]+=1
            except Exception as exc:
                report["recorder_errors"]+=1
                report["last_recorder_error"]=type(exc).__name__
                LOG.warning("Rejeu historique HA: %s",type(exc).__name__)
            report["sources"]={k:v.report() for k,v in candidates.items()}
            update_status(history_replay=dict(report))
            time.sleep(.15)
        report["status"]="complete" if not report["recorder_errors"] and not report["archive_errors"] and not report["budget_limited"] else "partial"
        # Never replace existing model.json or thermal_shadow.json.
        atomic_json(root/"history_replay.json",{"schema":1,"report":report,
                    "models":{k:v.weights() for k,v in candidates.items()}})
        LOG.info("Rejeu thermique: %s fichiers, %s lots HA, %s",report["archive_files"],report["recorder_days"],report["status"])
    except Exception as exc:
        report["status"]="error"
        report["error"]=type(exc).__name__
        LOG.warning("Rejeu thermique: %s",type(exc).__name__)
    update_status(history_replay=dict(report))

def load_replay_validators(root):
    try:
        data=json.loads((root/"history_replay.json").read_text())
        if data.get("schema")!=1: return {}
        validators={}
        for key,group in data["models"].items():
            trained=group["thermal"]
            # Reuse weights, reset errors and counts for genuinely future scoring.
            rooms={k:{"signature":m["signature"],"w":list(m["w"]),"n":0,"ae":0.,"baseline_ae":0.,
                     "legacy_ae":0.,"paired_n":0,"paired_ae":0.}
                   for k,m in trained.items() if m["n"]>=5 and len(m["w"])==thermal.N_FEATURES}
            if rooms: validators[key]=thermal.Shadow(rooms)
        return validators
    except (OSError,ValueError,TypeError,KeyError):
        return {}


def update_status(**kwargs):
    with LOCK:
        STATUS.update(kwargs)


# Human annotations are descriptive only; never execute notes or replace raw states.
KNOWLEDGE_LOCK = threading.Lock()
KNOWLEDGE = {"schema":1,"entities":{},"events":[]}
PROFILES = {"schema":1,"rooms":{}}
CATALOG = {}
CSRF = uuid.uuid4().hex + uuid.uuid4().hex
ROLES = {"chauffage","ecs","energie","meteo","hydraulique","presence","ouvrants",
         "piscine","recharge","climatisation","reseau","autre","ignore","incertain"}
EVENT_TYPES = {"rideaux","invites","cheminee","reglage","capteur","autre","maintenance"}

def validate_knowledge(payload, catalog, current, now):
    if not isinstance(payload,dict):
        raise ValueError("Objet JSON attendu")
    result = {"schema":1,"entities":dict(current["entities"]),"events":list(current["events"])}
    kind = payload.get("kind")
    if kind == "entity":
        eid, role, note = payload.get("entity_id"), payload.get("role"), payload.get("note","")
        if not isinstance(eid,str) or eid not in catalog or eid.split(".",1)[0] in PRIVATE:
            raise ValueError("Entité inconnue ou privée")
        if not isinstance(role,str) or role not in ROLES or not isinstance(note,str) or len(note)>1000:
            raise ValueError("Rôle ou note invalide")
        if len(result["entities"])>=3000 and eid not in result["entities"]:
            raise ValueError("Limite des annotations atteinte")
        result["entities"][eid]={"role":role,"note":note.strip(),"updated_at":now}
    elif kind == "event":
        category,note = payload.get("category"),payload.get("note")
        if not isinstance(category,str) or category not in EVENT_TYPES or not isinstance(note,str) or not note.strip() or len(note)>1000:
            raise ValueError("Catégorie ou description invalide")
        if len(result["events"])>=10000:
            raise ValueError("Limite du journal atteinte")
        result["events"].append({"id":uuid.uuid4().hex,"category":category,"note":note.strip(),"at":now})
    elif kind == "remove":
        eid=payload.get("entity_id")
        if not isinstance(eid,str) or eid not in result["entities"]:
            raise ValueError("Annotation inexistante")
        del result["entities"][eid]
    elif kind == "remove_event":
        event_id=payload.get("id")
        if not isinstance(event_id,str) or not any(e.get("id")==event_id for e in result["events"]):
            raise ValueError("Événement inexistant")
        result["events"]=[e for e in result["events"] if e.get("id")!=event_id]
    else:
        raise ValueError("Action inconnue")
    return result

def load_knowledge(path):
    try:
        data=json.loads(path.read_text())
        if (data.get("schema")!=1 or not isinstance(data.get("entities"),dict)
            or not isinstance(data.get("events"),list)
            or len(data["entities"])>3000 or len(data["events"])>10000
            or not all(isinstance(v,dict) and isinstance(v.get("role"),str)
                       and v["role"] in ROLES and isinstance(v.get("note"),str)
                       for v in data["entities"].values())
            or not all(isinstance(v,dict) and isinstance(v.get("note"),str)
                       and isinstance(v.get("id"),str) for v in data["events"])):
            raise ValueError("schema")
        return data
    except FileNotFoundError:
        return {"schema":1,"entities":{},"events":[]}
    except Exception:
        LOG.warning("Mémoire humaine illisible; écriture bloquée pour préserver le fichier")
        return None

def suggest_role(eid,r):
    """Conservative, descriptive suggestions only; not equipment diagnosis."""
    domain,name=eid.split(".",1)
    a=r.get("a",{})
    unit=a.get("unit_of_measurement")
    dc=a.get("device_class")
    def has(*words):
        return any(w in name for w in words)
    def suggestion(role,note):
        return {"role":role,"note":note,"source":"automatic_rule"}
    if has("frost_protection","protection_contre_le_gel","antiice"):
        return suggestion("chauffage","Protection hors gel ou seuil associé. Un état inconnu ne signifie pas que la protection est désactivée.")
    if has("overheat_protection","protection_contre_la_surchauffe"):
        return suggestion("chauffage","Protection contre la surchauffe ou seuil associé. État physique non confirmé.")
    if domain=="cover":
        return suggestion("ouvrants","Volet, store ou autre ouvrant. Un état inconnu ne confirme ni position ni fermeture.")
    if has("hot_water","ecs_","ballon_ecs","eau_chaude"):
        return suggestion("ecs","Entité liée à l'eau chaude sanitaire. Mesure ou commande à distinguer selon son type.")
    if has("fioul","linky","tempo","ecojoko","consommation","energie","energy","puissance","power"):
        return suggestion("energie","Entité énergétique probable. Ne pas additionner sans vérifier les doublons, les unités et le périmètre.")
    if has("wilo","zone_c_pump","pompe_circuit","delta_t","chauffage_c_melange"):
        return suggestion("hydraulique","Entité liée au circuit hydraulique ou à sa régulation. Une valeur absente ne vaut pas zéro.")
    if has("diematic","zone_a_","zone_b_","zone_c_","chauffage_c","trial_boiler","burner","bruleur","mode_vacances"):
        return suggestion("chauffage","Paramètre ou état de régulation du chauffage probable. Usage exact à confirmer si nécessaire.")
    if has("pac_piscine","filtration_piscine","pompe_piscine"):
        return suggestion("piscine","Équipement lié à la piscine.")
    if has("g6_","g6bullet") and has("lux_trigger","plage_dynamique","infrared","disk_write"):
        return suggestion("autre","Réglage ou diagnostic de caméra, sans usage thermique direct identifié.")
    if has("wall_connector","wallconnector","tesla_charg"):
        return suggestion("recharge","Équipement ou donnée de recharge électrique probable.")
    if has("wifi","wi_fi","rssi","signal_strength","uptime","firmware","ip_address"):
        return suggestion("reseau","Information de connectivité ou diagnostic technique probable.")
    if domain=="weather" or has("weather","meteo","ext_temp","outdoor_temperature"):
        return suggestion("meteo","Donnée météorologique ou température extérieure probable.")
    if dc in ("energy","power","current","voltage") or unit in ("kWh","Wh","W","kW","A","V"):
        return suggestion("energie","Grandeur électrique selon l'unité ou la classe Home Assistant. Source et périmètre à vérifier.")
    return None

def make_catalog(rows):
    # Never retain arbitrary raw strings, GPS, attributes or secret text.
    return {eid:{"quality":r["q"],"state":r["s"],"age":r["age"],
                 "unit":r["a"].get("unit_of_measurement"),"suggestion":suggest_role(eid,r)}
            for eid,r in rows.items() if eid.split(".",1)[0] not in PRIVATE}

def knowledge_view():
    with KNOWLEDGE_LOCK:
        current=KNOWLEDGE or {"entities":{},"events":[]}
        return {"writable":KNOWLEDGE is not None,"csrf":CSRF,
                "catalog":CATALOG,"annotations":current["entities"],
                "events":current["events"][-100:],"event_count":len(current["events"])}

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/":
            body = Path(__file__).with_name("dashboard.html").read_text(encoding="utf-8").replace("__APP_VERSION__",APP_VERSION).encode("utf-8")
            content_type = "text/html; charset=utf-8"
        elif path == "/api/thermal/profiles":
            with KNOWLEDGE_LOCK:
                body=json.dumps({"writable":PROFILES is not None,"profiles":PROFILES},ensure_ascii=False,allow_nan=False).encode()
            content_type = "application/json; charset=utf-8"
        elif path == "/api/knowledge/session":
            with KNOWLEDGE_LOCK:
                body=json.dumps({"writable":KNOWLEDGE is not None,"csrf":CSRF}).encode()
            content_type = "application/json; charset=utf-8"
        elif path == "/api/knowledge/entity":
            from urllib.parse import urlsplit, parse_qs
            eid=parse_qs(urlsplit(self.path).query).get("id",[""])[0]
            with KNOWLEDGE_LOCK:
                body=json.dumps({"entity_id":eid,"observed":eid in CATALOG,
                    "annotation":(KNOWLEDGE or {}).get("entities",{}).get(eid)},ensure_ascii=False).encode()
            content_type = "application/json; charset=utf-8"
        elif path == "/api/knowledge/summary":
            with KNOWLEDGE_LOCK:
                annotations=(KNOWLEDGE or {}).get("entities",{})
                issues={k:v for k,v in CATALOG.items() if v["quality"]!="ok"}
                body=json.dumps({"issues":len(issues),
                    "suggested":sum(bool(v.get("suggestion")) for v in issues.values()),
                    "needs_review":sum(not v.get("suggestion") and k not in annotations for k,v in issues.items()),
                    "annotated":len(annotations)},ensure_ascii=False).encode()
            content_type = "application/json; charset=utf-8"
        elif path == "/api/knowledge":
            body = json.dumps(knowledge_view(),ensure_ascii=False,allow_nan=False).encode()
            content_type = "application/json; charset=utf-8"
        elif path in ("/health", "/api/status"):
            with LOCK:
                body = json.dumps(STATUS, ensure_ascii=False, allow_nan=False, indent=2).encode()
            content_type = "application/json; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        global KNOWLEDGE,PROFILES
        path=self.path.split("?")[0]
        if path not in ("/api/knowledge","/api/thermal/profiles"):
            self.send_error(404)
            return
        # Custom per-boot CSRF token; no CORS, no external access or service calls.
        import hmac
        if not hmac.compare_digest(self.headers.get("X-IA-CSRF",""),CSRF):
            self.send_error(403)
            return
        if self.headers.get("Content-Type","").split(";")[0].strip()!="application/json":
            self.send_error(415)
            return
        try:
            size=int(self.headers.get("Content-Length","0"))
            if not 0<size<=(32768 if path=="/api/thermal/profiles" else 8192):
                raise ValueError("Taille invalide")
            self.connection.settimeout(5)
            payload=json.loads(self.rfile.read(size))
            with KNOWLEDGE_LOCK:
                if path=="/api/thermal/profiles":
                    if PROFILES is None:
                        raise OSError("Profil thermique en lecture seule")
                    next_data=thermal.validate_profiles(payload,CATALOG)
                    atomic_json(DATA/"thermal_profiles.json",next_data)
                    PROFILES=next_data
                else:
                    if KNOWLEDGE is None:
                        raise OSError("Mémoire en lecture seule")
                    next_data=validate_knowledge(payload,CATALOG,KNOWLEDGE,
                                dt.datetime.now(dt.timezone.utc).isoformat())
                    atomic_json(DATA/"human_knowledge.json",next_data)
                    KNOWLEDGE=next_data
            status,response=200,{"saved":True}
        except (ValueError,TypeError,UnicodeError) as exc:
            status,response=400,{"error":str(exc)[:200]}
        except Exception:
            status,response=503,{"error":"Mémoire non enregistrée; vérifier le journal"}
        body=json.dumps(response,ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type","application/json; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Length",str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass

def main():
    global KNOWLEDGE,CATALOG,PROFILES
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    options = json.loads(Path("/data/options.json").read_text())
    interval = max(60, min(300, int(options.get("poll_seconds",60))))
    days = max(30,min(365,int(options.get("retention_days",365))))
    max_bytes = max(1,min(8,int(options.get("max_storage_gib",5))))*1024**3
    DATA.mkdir(parents=True, exist_ok=True)
    KNOWLEDGE = load_knowledge(DATA/"human_knowledge.json")
    model_path = DATA/"model.json"
    model = Learner(load_model(model_path))
    PROFILES=thermal.load_profiles(DATA/"thermal_profiles.json")
    shadow_path=DATA/"thermal_shadow.json"
    shadow=thermal.Shadow(thermal.load_shadow(shadow_path))
    solar_path=DATA/"thermal_solar.json"
    solar_model=thermal.Shadow(thermal.load_shadow(solar_path))
    journal = SettingsJournal(DATA/"settings_journal.json")
    try:
        journal.backfill(DATA,time.time())
        journal.checkpoint(time.time())
    except Exception as exc:
        journal.error=type(exc).__name__
        LOG.warning("Journal des réglages: %s",journal.error)
    journal_view=journal.view(time.time())
    last_journal_save=0
    energy=EnergyObserver(DATA/"energy_observer.json")
    try:
        energy.backfill(DATA,time.time())
        energy.checkpoint(time.time())
        energy_view=energy.view(time.time())
    except Exception as exc:
        energy.error=type(exc).__name__
        energy_view={"error":energy.error,"control":False}
        LOG.warning("Observation énergétique: %s",energy.error)
    last_energy_save=0
    experiment={"stage":"initialisation","control":False}
    diagnostics={"status":"initialisation","control":False}
    last_diagnostic=0
    server = ThreadingHTTPServer(("0.0.0.0",8099), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    LOG.info("Observation seule; aucun service HA ni API externe; intervalle=%ss",interval)
    replay_thread=threading.Thread(target=historical_worker,args=(DATA,(PROFILES or {}).get("rooms",{}),time.time()),daemon=True)
    replay_thread.start()
    replay_validators=None
    long_live=None
    last_long_save=0
    last_prune = 0
    last_save = 0
    last_shadow_save = 0
    last_solar_save = 0
    consecutive = 0
    total_cycles = 0
    failures = 0
    while True:
        start = time.monotonic()
        now = time.time()
        try:
            raw = read_states()
            rows = clean(raw,now)
            if not rows:
                raise ValueError("no usable entity records")
            if now-last_prune >= 3600:
                prune(DATA,days,max_bytes,now)
                last_prune=now
            with KNOWLEDGE_LOCK:
                CATALOG=make_catalog(rows)
            size=archive(DATA,{"schema":1,"ts":now,"boot":BOOT,"entities":rows},now)
            try:
                changed=journal.observe(now,rows)
                if changed:
                    model.reset_pending()
                    shadow.reset_pending()
                    solar_model.reset_pending()
                if changed or now-last_journal_save>=300:
                    journal.checkpoint(now)
                    journal_view=journal.view(now)
                    last_journal_save=now
            except Exception as exc:
                journal.error=type(exc).__name__
                journal_view={"error":journal.error,"observational_only":True}
                LOG.warning("Journal des réglages: %s",journal.error)
            try:
                energy.observe(now,rows)
                if now-last_energy_save>=300:
                    energy.checkpoint(now)
                    energy_view=energy.view(now)
                    last_energy_save=now
            except Exception as exc:
                energy.error=type(exc).__name__
                energy_view={"error":energy.error,"control":False}
                LOG.warning("Observation énergétique: %s",energy.error)
            consecutive += 1
            total_cycles += 1
            preds = model.observe(now,rows) if consecutive>=3 else {}
            if now-last_save>=300:
                atomic_json(model_path,{"schema":1,"rooms":model.rooms})
                last_save=now
            # Shadow failure must never interrupt the existing observation and learner.
            shadow_preds={}
            solar_preds={}
            solar_error=None
            shadow_error=None
            with KNOWLEDGE_LOCK:
                profiles=(PROFILES or {}).get("rooms",{})
                profile_ok=PROFILES is not None
            try:
                if consecutive>=3 and profile_ok:
                    base_profiles={k:{a:b for a,b in p.items() if a not in ("solar_surfaces","solar_cover_memory")} for k,p in profiles.items()}
                    shadow_preds=shadow.observe(now,rows,features(rows),base_profiles,preds)
                if now-last_shadow_save>=300:
                    atomic_json(shadow_path,{"schema":1,"rooms":shadow.rooms})
                    last_shadow_save=now
            except Exception as exc:
                shadow.reset_pending()
                shadow_error=type(exc).__name__
                LOG.warning("Modele thermique experimental: %s",shadow_error)
            try:
                solar_profiles={k:p for k,p in profiles.items() if p.get("solar_surfaces")}
                if consecutive>=3 and profile_ok:
                    solar_preds=solar_model.observe(now,rows,features(rows),solar_profiles,shadow_preds)
                if now-last_solar_save>=300:
                    atomic_json(solar_path,{"schema":1,"rooms":solar_model.rooms})
                    last_solar_save=now
            except Exception as exc:
                solar_model.reset_pending()
                solar_error=type(exc).__name__
                LOG.warning("Modele solaire experimental: %s",solar_error)
            try:
                with KNOWLEDGE_LOCK:
                    knowledge=KNOWLEDGE
                experiment=experiment_view(energy,knowledge,now,preds,rows)
            except Exception as exc:
                experiment={"stage":"data_error","error":type(exc).__name__,"control":False}
                LOG.warning("Conseiller experimental: %s",type(exc).__name__)
            if now-last_diagnostic>=300:
                try:
                    diagnostics=diagnostic_view(journal,now,rows,preds,shadow_preds)
                    last_diagnostic=now
                except Exception as exc:
                    diagnostics={"status":"data_error","error":type(exc).__name__,"control":False}
                    LOG.warning("Diagnostic autonome: %s",type(exc).__name__)
            if replay_validators is None and not replay_thread.is_alive():
                replay_validators=load_replay_validators(DATA)
            replay_live={}
            if replay_validators and consecutive>=3 and profile_ok:
                try:
                    for key,validator in replay_validators.items():
                        p=validator.observe(now,rows,features(rows),base_profiles,shadow_preds)
                        replay_live[key]={"rooms":len(p),"paired_evaluations":sum(m["paired_n"] for m in validator.rooms.values()),
                            "predictions":p,"validated":False}
                except Exception as exc:
                    LOG.warning("Evaluation du rejeu: %s",type(exc).__name__)
            long_view={"status":"historical_training","control":False,"horizons_hours":list(LONG_HOURS)}
            try:
                if long_live is None and not replay_thread.is_alive():
                    long_live=load_long_live(DATA)
                if long_live is not None and consecutive>=3 and profile_ok:
                    long_view={"status":"live_evaluation","control":False,"horizons_hours":list(LONG_HOURS),"models":{}}
                    for k,ml in long_live.items():
                        lp=ml.observe(now,rows,profiles)
                        long_view["models"][k]={"predictions":lp,"scores":ml.summary()}
                    if now-last_long_save>=300:
                        atomic_json(DATA/"long_horizon_live.json",{"schema":1,"models":{k:m.rooms for k,m in long_live.items()}})
                        last_long_save=now
            except Exception as exc:
                long_view={"status":"error","error":type(exc).__name__,"control":False}
                LOG.warning("Previsions multi-horizons: %s",type(exc).__name__)
            q={}
            for r in rows.values():
                q[r["q"]]=q.get(r["q"],0)+1
            update_status(phase="observation", last_snapshot=dt.datetime.fromtimestamp(now,dt.timezone.utc).isoformat(),
                          entities=len(rows), quality=q, room_predictions=preds, snapshot_bytes=size,
                          boot=BOOT, consecutive=consecutive, last_error=None,
                          session_samples=total_cycles, session_failures=failures,
                          storage_bytes=sum(p.stat().st_size for p in DATA.glob("obs-*.jsonl.gz")),
                          storage_limit_bytes=max_bytes, retention_days=days, poll_seconds=interval,
                          learned_samples=sum(m["n"] for m in model.rooms.values()),
                          learned_rooms=sum(m["n"]>0 for m in model.rooms.values()),
                          settings_journal=journal_view, energy_observation=energy_view, experiments=experiment, diagnostics=diagnostics,
                          historical_live_validation=replay_live,long_horizon=long_view,
                          diematic_freshness={"status":rows.get(DIEMATIC_PROOF,{}).get("proof_status","missing"),
                              "proof_age_seconds":round(now-rows[DIEMATIC_PROOF]["s"],1) if number(rows.get(DIEMATIC_PROOF,{}).get("s")) is not None else None,
                              "confirmed_count":sum(r.get("freshness_source")=="modbus_confirmed" for r in rows.values()),
                              "entities":{eid:{k:rows[eid].get(k) for k in ("s","q","age","reported_age","freshness_source")} for eid in DIEMATIC_KEYS if eid in rows}},
                          thermal_shadow={"configured_rooms":len(profiles),"profile_ok":profile_ok,
                              "predictions":shadow_preds,"error":shadow_error,"control":False},
                          solar_shadow={"configured_rooms":len(solar_profiles),"context":thermal.solar_context(rows),
                              "predictions":solar_preds,"error":solar_error,"control":False})
            if consecutive<=3 or consecutive%10==0:
                LOG.info("Collecte: %s entites, qualite=%s, modeles=%s, archive=%s octets",
                         len(rows),q,len(preds),size)
        except Exception as exc:
            consecutive=0
            failures += 1
            model.reset_pending()
            model.last=None
            shadow.reset_pending()
            solar_model.reset_pending()
            update_status(phase="degrade", room_predictions={}, consecutive=0,
                          experiments={"stage":"data_error","control":False}, diagnostics={"status":"data_error","control":False},
                          long_horizon={"status":"data_error","control":False},
                          last_error=type(exc).__name__, session_failures=failures)
            LOG.warning("Observation interrompue: %s",type(exc).__name__)
        time.sleep(max(interval-(time.monotonic()-start),10))

if __name__=="__main__":
    main()
,manifest,re.M)
        return match.group(1) if match else "inconnue"
    except OSError:
        return "inconnue"

APP_VERSION=installed_version()
STATUS = {"phase": "initialisation", "control": False, "external_api": False,"version":APP_VERSION}
LOCK = threading.Lock()

def number(x):
    if isinstance(x, bool) or x is None:
        return None
    try:
        n = float(x)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError, OverflowError):
        return None

def timestamp(s):
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError, TypeError, OverflowError):
        return None

def scalar(v):
    n = number(v)
    if n is not None:
        return n
    if isinstance(v, str) and v.lower() in ENUMS:
        return v.lower()
    return None


# Source-specific freshness: unchanged MQTT states remain valid if an actual
# complete Modbus read confirms them. Keep original HA report age for audit.
DIEMATIC_PROOF = "sensor.diematic_read_confirmation"
DIEMATIC_KEYS = {
    "sensor."+k:k for k in ("ext_temp","boiler_temp","zone_c_departure_temp",
                             "hot_water_temp","zone_c_target_temp")
}
DIEMATIC_KEYS.update({"binary_sensor."+k:k for k in ("hot_water_pump","zone_c_pump",
    "burner_stage1_command","burner_stage2_command","zone_c_valve_open_command","zone_c_valve_close_command")})
PROOF_MAX_AGE=180

def confirm_diematic(rows, now):
    proof=rows.get(DIEMATIC_PROOF)
    if proof is None:
        return {"status":"not_available","confirmed":0}
    stamp=number(proof.get("s"))
    attrs=proof.get("a",{})
    attr_stamp=number(attrs.get("read_at"))
    age=now-stamp if stamp is not None else None
    live=proof.get("q")=="ok" and age is not None and -5<=age<=PROOF_MAX_AGE and stamp==attr_stamp
    proof["proof_status"]="live" if live else "stale_or_invalid"
    count=0
    for eid,key in DIEMATIC_KEYS.items():
        row=rows.get(eid)
        if row is None or row.get("q")!="ok":
            continue
        reported=row.get("age")
        row["reported_age"]=reported
        val=attrs.get(key)
        if live and val is not None:
            # The timestamp/value pair proves a matching stable state.
            # A newer valid HA report can precede the next minute proof.
            if row["s"]==val:
                row["age"]=round(max(0,age),1)
                row["freshness_source"]="modbus_confirmed"
                count+=1
                continue
            if reported is not None and -5<=reported<=min(PROOF_MAX_AGE,age+2):
                row["freshness_source"]="newer_ha_report"
                continue
        row["q"]="old_report" if not live else "unconfirmed"
        row["freshness_source"]="modbus_unconfirmed"
    return {"status":"live" if live else "stale_or_invalid","confirmed":count,
            "proof_age_seconds":round(age,1) if age is not None else None}

def clean(raw, now):
    out = {}
    for r in raw:
        eid = r.get("entity_id", "")
        domain = eid.split(".", 1)[0]
        if domain not in DOMAINS or not eid or len(eid) > 250:
            continue
        a = r.get("attributes") or {}
        state = scalar(r.get("state"))
        if domain in PRIVATE:
            state = "home" if state == "home" else "not_home" if state == "not_home" else None
        attrs = {}
        if domain not in PRIVATE:
            for k in ATTRS:
                if k not in a:
                    continue
                v = a[k]
                if k in {"unit_of_measurement", "temperature_unit", "device_class", "state_class"}:
                    if isinstance(v, str) and len(v) <= 40:
                        attrs[k] = v
                else:
                    val = scalar(v)
                    if val is not None:
                        attrs[k] = val
        if eid == DIEMATIC_PROOF:
            for k in ("read_at",*DIEMATIC_KEYS.values()):
                v=scalar(a.get(k))
                if v is not None:
                    attrs[k]=v
        report = timestamp(r.get("last_reported") or r.get("last_updated"))
        age = round(now - report, 1) if report is not None else None
        quality = "ok"
        if r.get("state") in {"unknown", "unavailable"}:
            quality = r["state"]
        elif age is None or age < -60:
            quality = "timestamp"
        elif domain == "climate" and age > 3600:
            quality = "old_report"
        elif state is None and not attrs:
            quality = "unsupported_state"
        out[eid] = {"s": state, "a": attrs, "age": age, "q": quality}
    confirm_diematic(out,now)
    return out

def read_states():
    # Only a GET of cached HA states: no service endpoint, no direct Netatmo polling.
    req = urllib.request.Request("http://supervisor/core/api/states",
          headers={"Authorization": "Bearer " + os.environ["SUPERVISOR_TOKEN"]},
          method="GET")
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = json.load(resp)
    if not isinstance(raw, list) or not raw:
        raise ValueError("empty or invalid HA snapshot")
    return raw

def atomic_json(path, data):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, allow_nan=False, separators=(",", ":"))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

def prune(root, days, max_bytes, now):
    files = sorted(root.glob("obs-*.jsonl.gz"), key=lambda p: p.stat().st_mtime)
    total = sum(p.stat().st_size for p in files)
    for p in files:
        st = p.stat()
        if st.st_mtime < now - days * 86400 or total > max_bytes:
            total -= st.st_size
            p.unlink()
    return total

def archive(root, row, now):
    if shutil.disk_usage(root).free < 5 * 1024**3:
        raise OSError("reserve disque de 5 Gio atteinte")
    hour = dt.datetime.fromtimestamp(now, dt.timezone.utc).strftime("%Y%m%d-%H")
    path = root / ("obs-" + hour + "-" + BOOT + ".jsonl.gz")
    # Each sample is a standalone gzip member with CRC; never append to a prior boot.
    payload = json.dumps(row, allow_nan=False, separators=(",", ":")).encode() + b"\n"
    blob = gzip.compress(payload, compresslevel=3)
    with path.open("ab") as f:
        f.write(blob)
        f.flush()
        os.fsync(f.fileno())
    return len(blob)

def value(rows, eid, lo, hi, max_age=None):
    r = rows.get(eid, {})
    if r.get("q") != "ok":
        return None
    if max_age is not None and (r.get("age") is None or not -60 <= r["age"] <= max_age):
        return None
    n = number(r.get("s"))
    return n if n is not None and lo <= n <= hi else None

def features(rows):
    ext = value(rows, "sensor.ext_temp", -40, 55, 1800)
    dep = value(rows, "sensor.zone_c_departure_temp", 0, 100, 1800)
    if ext is None or dep is None:
        return {}
    ecs = rows.get("binary_sensor.hot_water_pump", {})
    pump = rows.get("binary_sensor.zone_c_pump", {})
    if ecs.get("q") != "ok" or pump.get("q") != "ok" or ecs.get("s") not in ("on","off") or pump.get("s") not in ("on","off"):
        return {}
    out = {}
    for eid, r in rows.items():
        if not eid.startswith("climate.") or eid in EXCLUDE_ROOMS or r["q"] != "ok":
            continue
        a = r["a"]
        t, target = number(a.get("current_temperature")), number(a.get("temperature"))
        if t is None or target is None or not 5 <= t <= 35 or not 5 <= target <= 35:
            continue
        action = a.get("hvac_action")
        if action not in ("heating", "idle", "off"):
            continue
        heat = action == "heating"
        x = [1.0, (ext-t)/30, (dep-t)/60 if heat and pump["s"]=="on" else 0,
             float(heat), float(ecs["s"]=="on"), max(-1,min(1,(target-t)/5))]
        out[eid] = (t, target, x)
    return out

class Learner:
    """Online linear model of 30 minute temperature change, prequential scoring.
    Constant operating conditions only; not a causal model or MPC yet."""
    def __init__(self, saved=None):
        self.rooms = saved if isinstance(saved, dict) else {}
        self.pending = {}
        self.last = None
        self.settings = None

    def reset_pending(self):
        self.pending.clear()

    def observe(self, now, rows):
        setting_ids = ("sensor.zone_c_heating_slope", "sensor.trial_valve_band",
                       "number.zone_c_temp_day", "number.zone_c_temp_night")
        # Only slow physical settings invalidate training windows, not normal commands.
        settings = tuple(rows.get(i, {}).get("s") for i in setting_ids[:2])
        if self.last is None or not 0 < now-self.last <= 180 or settings != self.settings:
            self.reset_pending()
        self.last, self.settings = now, settings
        f = features(rows)
        for eid in list(self.pending):
            if eid not in f:
                self.pending.pop(eid)
        result = {}
        for eid, (t, target, x) in f.items():
            m = self.rooms.setdefault(eid, {"w":[0.0]*6, "n":0, "ae":0., "baseline_ae":0.})
            if not isinstance(m.get("w"), list) or len(m["w"]) != 6:
                m = self.rooms[eid] = {"w":[0.0]*6, "n":0, "ae":0., "baseline_ae":0.}
            p = self.pending.get(eid)
            if p and (abs(target-p["target"]) > .01 or abs(t-p["last_t"]) > 1.5):
                self.pending.pop(eid)
                p = None
            if p:
                p["last_t"] = t
                if now-p["time"] >= HORIZON:
                    self.pending.pop(eid)
                    if now-p["time"] <= HORIZON+180 and abs(t-p["t"]) <= 3:
                        y = t-p["t"]
                        err = y-p["pred"]
                        m["n"] += 1
                        m["ae"] += abs(err)
                        m["baseline_ae"] += abs(y)
                        norm = 0.1 + sum(v*v for v in p["x"])
                        m["w"] = [max(-3,min(3,w+0.15*err*v/norm))
                                  for w,v in zip(m["w"],p["x"])]
                    p = None
            pred = max(-3,min(3,sum(w*v for w,v in zip(m["w"],x))))
            if not p:
                self.pending[eid] = {"time":now,"t":t,"target":target,"x":x,
                                     "pred":pred,"last_t":t}
            n=m["n"]
            result[eid] = {"temperature":round(t,2), "prediction_30min":round(t+pred,2),
                           "samples":n,"mae":round(m["ae"]/n,3) if n else None,
                           "baseline_mae":round(m["baseline_ae"]/n,3) if n else None,
                           "validated":False}
        return result

def load_model(path):
    try:
        obj = json.loads(path.read_text())
        if obj.get("schema") != 1 or not isinstance(obj.get("rooms"),dict):
            raise ValueError("schema")
        valid = {}
        for k,m in obj["rooms"].items():
            if (isinstance(m,dict) and isinstance(m.get("w"),list) and len(m["w"])==6
                and all(number(v) is not None and abs(float(v))<=3 for v in m["w"])
                and isinstance(m.get("n"),int) and m["n"]>=0
                and all(number(m.get(a)) is not None and float(m[a])>=0 for a in ("ae","baseline_ae"))):
                valid[k] = m
        return valid
    except FileNotFoundError:
        return {}
    except Exception:
        LOG.warning("Modele illisible: reprise sans apprentissage historique")
        try:
            path.rename(path.with_name("model-corrupt-"+BOOT+".json"))
        except OSError:
            pass
        return {}


# Local, descriptive change journal. Never writes to HA or changes a setpoint.
# Readback entities only; normal thermostat schedules and burner actions are
# observations, not hardware-setting changes.
WATCH_SETTINGS = {
    "sensor.boiler_max_temp": (40, 100),
    "sensor.boiler_min_temp": (0, 100),
    "sensor.zone_c_heating_slope": (0, 5),
    "sensor.trial_valve_band": (0, 50),
    "sensor.trial_boiler_band": (0, 50),
    "sensor.boiler_valve_offset_readback": (0, 40),
    "sensor.trial_boiler_pump_delay": (0, 120),
    "sensor.trial_burner_delay": (0, 120),
    "sensor.trial_burner_min_run": (0, 120),
    "sensor.trial_ecs_pump_delay": (0, 120),
    "sensor.trial_ecs_priority": (0, 10),
    "sensor.trial_pump_heating_delay": (0, 120),
    "number.hot_water_temp_day": (10, 80),
    "number.hot_water_temp_night": (10, 80),
}
JOURNAL_DAYS = 7
JOURNAL_HOURS = (6, 24, 72)

def journal_flag(rows, eid):
    r = rows.get(eid, {})
    return int(r["s"] == "on") if r.get("q") == "ok" and r.get("s") in ("on", "off") else None

def journal_metrics(rows):
    rooms = []
    for eid, r in rows.items():
        if not eid.startswith("climate.") or eid in EXCLUDE_ROOMS or r.get("q") != "ok":
            continue
        a = r.get("a", {})
        temp, target = number(a.get("current_temperature")), number(a.get("temperature"))
        if temp is not None and target is not None and 5 <= temp <= 35 and 5 <= target <= 35:
            rooms.append((max(0, target-temp), a.get("hvac_action")))
    actions = [x[1] == "heating" for x in rooms if x[1] in ("heating", "idle", "off")]
    return {
        "outdoor": value(rows, "sensor.ext_temp", -40, 55, 1800),
        "boiler": value(rows, "sensor.boiler_temp", 0, 120, 1800),
        "ecs": value(rows, "sensor.hot_water_temp", 0, 100, 1800),
        "departure": value(rows, "sensor.zone_c_departure_temp", 0, 110, 1800),
        "cloud": number(rows.get("weather.forecast_maison", {}).get("a", {}).get("cloud_coverage"))
            if rows.get("weather.forecast_maison", {}).get("q") == "ok" else None,
        "burner1": journal_flag(rows, "binary_sensor.burner_stage1_command"),
        "burner2": journal_flag(rows, "binary_sensor.burner_stage2_command"),
        "ecs_pump": journal_flag(rows, "binary_sensor.hot_water_pump"),
        "ecs_watts": value(rows, "sensor.chauffe_eau_puissance", 0, 10000, 600),
        "ecs_electric_on": journal_flag(rows, "switch.chauffe_eau"),
        "c_pump": journal_flag(rows, "binary_sensor.zone_c_pump"),
        "shelly_depart": value(rows, "sensor.shellyplusuni_c88a7beb1558_temperature_2", 0, 100, 180),
        "shelly_return": value(rows, "sensor.shellyplusuni_c88a7beb1558_temperature", 0, 100, 180),
        "comfort_deficit": round(sum(x[0] for x in rooms)/len(rooms), 3) if rooms else None,
        "heating_fraction": round(sum(actions)/len(actions), 3) if actions else None,
        "room_count": len(rooms),
    }

def journal_summary(samples, start, end):
    # Only adjacent samples with small gaps are integrated. No extrapolation
    # through outages; transitions and durations are sampled estimates.
    seq = [x for x in samples if start <= x["t"] < end]
    span = max(1, end-start)
    time_valid = 0.
    sums, durations, maxima, minima = {}, {}, {}, {}
    starts = {"burner1":0, "burner2":0, "ecs_pump":0}
    ecs_cycles = []
    ecs_start = None
    keys = ("outdoor","boiler","ecs","departure","cloud","burner1","burner2",
            "ecs_pump","ecs_watts","comfort_deficit","heating_fraction","room_count")
    for row in seq:
        for k in keys:
            v = row.get(k)
            if v is not None:
                maxima[k] = max(v, maxima.get(k, v))
                minima[k] = min(v, minima.get(k, v))
    for a,b in zip(seq, seq[1:]):
        dt_sec = b["t"]-a["t"]
        if not 0 < dt_sec <= 330:
            ecs_start = None
            continue
        time_valid += dt_sec
        for k in keys:
            v,w = a.get(k),b.get(k)
            if v is None or w is None:
                continue
            durations[k] = durations.get(k,0.)+dt_sec
            sums[k] = sums.get(k,0.)+v*dt_sec
            if k in starts and v == 0 and w == 1:
                starts[k] += 1
        p,q = a.get("ecs_pump"), b.get("ecs_pump")
        if p is None or q is None:
            ecs_start = None
        elif p == 0 and q == 1:
            ecs_start = b
        elif p == 1 and q == 0:
            if ecs_start is not None:
                ecs_cycles.append({"minutes":round((b["t"]-ecs_start["t"])/60,1),
                                   "initial_c":ecs_start.get("ecs"),"final_c":b.get("ecs")})
            ecs_start = None
    avg = {k:round(sums[k]/d,3) for k,d in durations.items() if d}
    return {
        "samples":len(seq), "coverage":round(min(100,100*time_valid/span),1),
        "metric_coverage":{k:round(min(100,100*d/span),1) for k,d in durations.items()},
        "mean":avg, "boiler_max_c":maxima.get("boiler"),"ecs_min_c":minima.get("ecs"),
        "ecs_max_c":maxima.get("ecs"),"burner1_starts_observed":starts["burner1"],
        "burner2_starts_observed":starts["burner2"],
        "burner1_minutes_estimated":round(sums["burner1"]/60,2) if "burner1" in sums else None,
        "burner2_minutes_estimated":round(sums["burner2"]/60,2) if "burner2" in sums else None,
        "ecs_pump_minutes_estimated":round(sums["ecs_pump"]/60,2) if "ecs_pump" in sums else None,
        "ecs_electric_kwh_estimated":round(sums["ecs_watts"]/3600000,3) if "ecs_watts" in sums else None,
        "ecs_completed_cycles":ecs_cycles[-30:],
        "ecs_completed_count":len(ecs_cycles),
    }

class SettingsJournal:
    def __init__(self, path):
        self.path = path
        self.data = {"schema":1,"last":{},"events":[],"samples":[],"last_ts":0.}
        self.error = None
        self.replay = {"files":0,"errors":0,"budget_limited":False}
        try:
            saved = json.loads(path.read_text())
            if (saved.get("schema") != 1 or not isinstance(saved.get("last"),dict)
                or not isinstance(saved.get("events"),list) or not isinstance(saved.get("samples"),list)
                or number(saved.get("last_ts")) is None):
                raise ValueError("journal schema")
            self.data = saved
        except FileNotFoundError:
            pass
        except Exception:
            self.error = "journal_unreadable"
            LOG.warning("Journal des réglages illisible; fichier préservé")

    def observe(self, now, rows, source="live"):
        if self.error or now <= self.data["last_ts"]:
            return False
        changed = False
        for eid,(lo,hi) in WATCH_SETTINGS.items():
            v = value(rows,eid,lo,hi)
            if v is None:
                continue
            previous = self.data["last"].get(eid)
            if previous and abs(v-previous["value"]) > 0.0001:
                self.data["events"].append({"entity_id":eid,"old":previous["value"],"new":v,
                    "observed_at":now,"previous_observed_at":previous["t"],"source":source,
                    "uncertain_timing":now-previous["t"]>330,"reports":{}})
                changed = True
            self.data["last"][eid] = {"value":v,"t":now}
        self.data["samples"].append({"t":now,**journal_metrics(rows)})
        self.data["last_ts"] = now
        self.data["events"] = self.data["events"][-1000:]
        # Retain enough time for the longest pre/post comparison (144 h).
        cutoff = now-JOURNAL_DAYS*86400
        if self.data["samples"][0]["t"] < cutoff:
            self.data["samples"] = [s for s in self.data["samples"] if s["t"] >= cutoff]
        return changed

    def backfill(self, root, now):
        if self.error:
            return
        # Read immutable observation archives, newest within bounded disk budget.
        # Group by UTC hour and sort within each hour across multiple boots.
        since = max(now-JOURNAL_DAYS*86400,self.data["last_ts"])
        selected = []
        budget = 64*1024**2
        for p in sorted(root.glob("obs-*.jsonl.gz"),reverse=True):
            if p.stat().st_mtime < since:
                continue
            size = p.stat().st_size
            if size > budget:
                self.replay["budget_limited"] = True
                break
            selected.append(p)
            budget -= size
        groups = {}
        for p in selected:
            groups.setdefault(p.name[:15],[]).append(p)
        for hour in sorted(groups):
            batch = []
            for p in groups[hour]:
                try:
                    with gzip.open(p,"rt",encoding="utf-8") as f:
                        for line in f:
                            row=json.loads(line)
                            t=number(row.get("ts"))
                            if t is not None and since < t <= now and isinstance(row.get("entities"),dict):
                                batch.append((t,row["entities"]))
                    self.replay["files"] += 1
                except (OSError,EOFError,ValueError,UnicodeError):
                    self.replay["errors"] += 1
            for t,rows in sorted(batch,key=lambda x:x[0]):
                self.observe(t,rows,"archive")

    def comparison(self, event, hours, now):
        t=event["observed_at"]
        span=min(hours*3600,max(0,now-t))
        overlaps=[{"entity_id":x["entity_id"],"observed_at":x["observed_at"]}
                  for x in self.data["events"] if x is not event and t-span <= x["observed_at"] <= t+span]
        if span < 60:
            return {"hours":hours,"elapsed_hours":round(span/3600,2),"status":"collecting",
                    "causal":False,"other_changes":overlaps}
        before=journal_summary(self.data["samples"],t-span,t)
        after=journal_summary(self.data["samples"],t,t+span)
        return {"hours":hours,"elapsed_hours":round(span/3600,2),
                "status":"complete_window" if span>=hours*3600 else "collecting",
                "before":before,"after":after,"other_changes":overlaps,
                "comparable_coverage":min(before["coverage"],after["coverage"])>=80,
                "causal":False}

    def checkpoint(self, now):
        if self.error:
            return
        # Freeze elapsed windows while their source data are still retained.
        for e in self.data["events"]:
            if now-e["observed_at"] > JOURNAL_DAYS*86400:
                continue
            for h in JOURNAL_HOURS:
                if str(h) not in e["reports"] and now-e["observed_at"] >= h*3600:
                    e["reports"][str(h)]=self.comparison(e,h,now)
        atomic_json(self.path,self.data)

    def view(self, now):
        latest=[]
        for e in self.data["events"][-5:]:
            item={k:v for k,v in e.items() if k!="reports"}
            item["comparisons"]=[e["reports"].get(str(h)) or self.comparison(e,h,now)
                                 for h in JOURNAL_HOURS]
            latest.append(item)
        return {"event_count":len(self.data["events"]),"latest":latest,
                "sample_count":len(self.data["samples"]),"replay":self.replay,"error":self.error,
                "observational_only":True,"fuel_liters_measured":False}



# Energy observation and counterfactual screening. All inputs are existing
# local cached states. No weather polling, writes, or autonomous control.
ENERGY_METRICS = ("outdoor","comfort","target","solar","ecs_temp","boiler_temp",
                  "heating","ecs_pump","burner","electric_w","ecs_w","fuel_l","ecs_electric_on")
ENERGY_SETTINGS = tuple(e for e in WATCH_SETTINGS if e != "sensor.trial_boiler_band")

def energy_row(now, rows):
    j = journal_metrics(rows)
    targets = []
    for eid,r in rows.items():
        if eid.startswith("climate.") and eid not in EXCLUDE_ROOMS and r.get("q")=="ok":
            a=r.get("a",{})
            t,sp=number(a.get("current_temperature")),number(a.get("temperature"))
            if t is not None and sp is not None and 5<=t<=35 and 5<=sp<=35:
                targets.append(sp)
    settings={eid:value(rows,eid,*WATCH_SETTINGS[eid]) for eid in ENERGY_SETTINGS}
    # A missing readback cannot stand in for a known configuration.
    valid_settings=all(settings.get(k) is not None for k in
        ("sensor.boiler_max_temp","sensor.zone_c_heating_slope","sensor.trial_valve_band",
         "number.hot_water_temp_day","number.hot_water_temp_night"))
    sun=rows.get("sun.sun",{})
    el=number(sun.get("a",{}).get("elevation")) if sun.get("q")=="ok" else None
    cloud=j["cloud"]
    solar=max(0,math.sin(math.radians(el)))*(1-cloud/100) if el is not None and cloud is not None and 0<=cloud<=100 else None
    return {"t":now,"settings":settings if valid_settings else None,
            "outdoor":j["outdoor"],"comfort":j["comfort_deficit"],
            "target":sum(targets)/len(targets) if targets else None,"solar":solar,
            "ecs_temp":j["ecs"],"boiler_temp":j["boiler"],"heating":j["heating_fraction"],
            "ecs_pump":j["ecs_pump"],"burner":j["burner1"],
            "ecs_electric_on":journal_flag(rows,"switch.chauffe_eau"),
            "electric_w":value(rows,"sensor.ecojoko_consommation_temps_reel",0,100000,180),
            "ecs_w":j["ecs_watts"],
            "fuel_l":value(rows,"sensor.fioul_suivi_fin_total",0,1e9,600),
            "fuel_price":value(rows,"input_number.fioul_prix_moyen",0,10)}

def new_energy_hour(hour,settings):
    return {"hour":hour,"settings":settings,"mixed":False,"coverage":0.,
            "sums":{},"seconds":{},"boiler_max":None,"ecs_min":None,"starts":0}

def add_energy_interval(h,a,b,seconds,full_seconds,transition):
    if a["settings"] is None or b["settings"] is None or a["settings"]!=b["settings"] or h["settings"]!=a["settings"]:
        h["mixed"]=True
    h["coverage"]+=seconds
    for k in ENERGY_METRICS:
        v,w=a.get(k),b.get(k)
        if v is None or w is None:
            continue
        if k=="fuel_l":
            # Do not count reset, delivery, implausible jump or missing samples.
            delta=w-v
            if not 0<=delta<=8*full_seconds/3600+0.08:
                continue
            amount=delta*seconds/full_seconds
        elif k in ("electric_w","ecs_w"):
            amount=v*seconds/3600000
        else:
            amount=v*seconds
        h["sums"][k]=h["sums"].get(k,0.)+amount
        h["seconds"][k]=h["seconds"].get(k,0.)+seconds
    for k,source,fn in (("boiler_max","boiler_temp",max),("ecs_min","ecs_temp",min)):
        vals=[v for v in (h[k],a.get(source),b.get(source)) if v is not None]
        h[k]=fn(vals) if vals else None
    if transition and a.get("burner")==0 and b.get("burner")==1:
        h["starts"]+=1

def energy_hour_view(h):
    mean={k:round(v/h["seconds"][k],4) for k,v in h["sums"].items()
          if k not in ("fuel_l","electric_w","ecs_w") and h["seconds"].get(k,0)>0}
    coverage={k:round(min(1,v/3600),4) for k,v in h["seconds"].items()}
    result={"hour":h["hour"],"settings":None if h["mixed"] else h["settings"],
            "coverage":round(min(1,h["coverage"]/3600),4),"metric_coverage":coverage,
            "mean":mean,"boiler_max":h["boiler_max"],"ecs_min":h["ecs_min"],"burner_starts_observed":h["starts"]}
    for out,k in (("fuel_l","fuel_l"),("electric_kwh","electric_w"),("ecs_kwh","ecs_w")):
        result[out]=round(h["sums"][k],5) if k in h["sums"] else None
    return result

def energy_rate(h,key):
    metric={"fuel_l":"fuel_l","electric_kwh":"electric_w","ecs_kwh":"ecs_w"}[key]
    c=h.get("metric_coverage",{}).get(metric,0)
    n=h.get(key)
    return n/c if n is not None and c>=.9 else None

def hour_distance(a,b):
    d=abs(int(a//3600)%24-int(b//3600)%24)
    return min(d,24-d)

def energy_forecast(hours,now,settings,outdoor,history,key):
    if outdoor is None or settings is None:
        return {"estimate":None,"reason":"missing_configuration_or_weather"}
    eligible=[h for h in history if h["hour"]+3600<=now and h["settings"]==settings
              and energy_rate(h,key) is not None and h["mean"].get("outdoor") is not None
              and h["metric_coverage"].get("outdoor",0)>=.8]
    predictions=[]
    for n in range(hours):
        t=now+n*3600
        candidates=[h for h in eligible if hour_distance(t,h["hour"])<=2
                    and abs(h["mean"]["outdoor"]-outdoor)<=3]
        candidates.sort(key=lambda h: abs(h["mean"]["outdoor"]-outdoor)+hour_distance(t,h["hour"]))
        candidates=candidates[:12]
        if len(candidates)<3 or len({h["hour"]//86400 for h in candidates})<2:
            return {"estimate":None,"reason":"insufficient_comparable_hours","matched_forecast_hours":n}
        rates=[energy_rate(h,key) for h in candidates]
        predictions.append(sum(rates)/len(rates))
    return {"estimate":round(sum(predictions),2),"matched_forecast_hours":hours,
            "assumption":"constant_outdoor_temperature_and_unchanged_settings",
            "validated":False}

def energy_compare(history,settings):
    # Screen alternatives changing one readback only. Do not infer causality
    # or propose new unobserved configurations.
    if settings is None:
        return []
    key="sensor.boiler_max_temp"
    current=[h for h in history if h["settings"]==settings]
    alternatives={}
    for h in history:
        other=h["settings"]
        if other is None or other.get(key)==settings.get(key):
            continue
        if {k:v for k,v in other.items() if k!=key}=={k:v for k,v in settings.items() if k!=key}:
            alternatives.setdefault(other.get(key),[]).append(h)
    def comparable(h):
        return (energy_rate(h,"fuel_l") is not None and h["ecs_min"] is not None
                and all(h["mean"].get(k) is not None and h["metric_coverage"].get(k,0)>=.8
                        for k in ("outdoor","solar","target","comfort","ecs_temp")))
    result=[]
    for alt,records in alternatives.items():
        pairs=[]
        available=[h for h in records if comparable(h)]
        for h in current:
            if not comparable(h):
                continue
            matches=[b for b in available if hour_distance(h["hour"],b["hour"])<=2
                and abs(h["mean"]["outdoor"]-b["mean"]["outdoor"])<=2
                and abs(h["mean"]["solar"]-b["mean"]["solar"])<=.2
                and abs(h["mean"]["target"]-b["mean"]["target"])<=.5
                and abs(h["mean"]["ecs_temp"]-b["mean"]["ecs_temp"])<=4]
            if matches:
                b=min(matches,key=lambda x:abs(h["mean"]["outdoor"]-x["mean"]["outdoor"])+hour_distance(h["hour"],x["hour"]))
                pairs.append((h,b))
                available.remove(b)
        item={"parameter":key,"current":settings.get(key),"alternative":alt,"matched_hours":len(pairs),
              "causal":False,"recommendation":None}
        if len(pairs)>=6:
            for idx,label in ((0,"current_observed"),(1,"alternative_observed")):
                arr=[p[idx] for p in pairs]
                item[label]={"fuel_l_per_hour":round(sum(energy_rate(h,"fuel_l") for h in arr)/len(arr),3),
                    "comfort_deficit_c":round(sum(h["mean"]["comfort"] for h in arr)/len(arr),3),
                    "ecs_min_c":min(h["ecs_min"] for h in arr),
                    "boiler_max_c":max((h["boiler_max"] for h in arr if h["boiler_max"] is not None),default=None)}
            item["status"]="observational_comparison_only"
        else:
            item["status"]="insufficient_matched_hours"
        result.append(item)
    return result

class EnergyObserver(SettingsJournal):
    def __init__(self,path):
        self.path=path
        self.error=None
        self.replay={"files":0,"errors":0,"budget_limited":False}
        self.data={"schema":1,"last_ts":0.,"prev":None,"hours":{}}
        try:
            saved=json.loads(path.read_text())
            if saved.get("schema")!=1 or not isinstance(saved.get("hours"),dict) or number(saved.get("last_ts")) is None:
                raise ValueError("energy schema")
            self.data=saved
        except FileNotFoundError:
            pass
        except Exception:
            self.error="energy_unreadable"

    def observe(self,now,rows,source="live"):
        if self.error or now<=self.data["last_ts"]:
            return False
        b=energy_row(now,rows)
        a=self.data["prev"]
        self.data["prev"]=b
        self.data["last_ts"]=now
        if a is not None and 0<now-a["t"]<=330:
            start=a["t"]
            duration=now-start
            while start<now:
                hour=int(start//3600)*3600
                end=min(now,hour+3600)
                h=self.data["hours"].setdefault(str(hour),new_energy_hour(hour,a["settings"]))
                add_energy_interval(h,a,b,end-start,duration,end==now)
                start=end
        cutoff=now-90*86400
        self.data["hours"]={k:v for k,v in self.data["hours"].items() if v["hour"]>=cutoff}
        return True

    def checkpoint(self,now):
        if not self.error:
            atomic_json(self.path,self.data)

    def view(self,now):
        all_hours=[energy_hour_view(h) for h in self.data["hours"].values() if h["hour"]+3600<=now]
        all_hours.sort(key=lambda h:h["hour"])
        prev=self.data["prev"] or {}
        settings,outdoor=prev.get("settings"),prev.get("outdoor")
        end=int(now//3600)*3600
        balances={}
        for n in (6,24,72):
            arr=[h for h in all_hours if end-n*3600<=h["hour"]<end]
            out={"window_end":end,"hours":n,"observed_hours":len(arr)}
            for k,m in (("fuel_l","fuel_l"),("electric_kwh","electric_w"),("ecs_kwh","ecs_w")):
                vals=[h[k] for h in arr if h[k] is not None]
                out[k]=round(sum(vals),3) if vals else None
                out[k+"_coverage"]=round(sum(h["metric_coverage"].get(m,0) for h in arr)/n,3)
            if out["fuel_l"] is not None and prev.get("fuel_price") is not None:
                out["fuel_cost_estimated_eur"]=round(out["fuel_l"]*prev["fuel_price"],2)
            balances[str(n)]=out
        predictions={str(h):{k:energy_forecast(h,end,settings,outdoor,all_hours,k)
                              for k in ("fuel_l","electric_kwh","ecs_kwh")} for h in (6,24,72)}
        # Retrospective, time-ordered one-hour validation versus recent mean.
        scores={}
        for key in ("fuel_l","electric_kwh","ecs_kwh"):
            errors=[]; baseline=[]
            for h in all_hours[-168:]:
                actual=energy_rate(h,key)
                if actual is None or h["settings"] is None:
                    continue
                older=[x for x in all_hours if x["hour"]<h["hour"]]
                # Use last observed outdoor temperature, not future realized weather.
                if not older or older[-1]["hour"]!=h["hour"]-3600:
                    continue
                pred=energy_forecast(1,h["hour"],h["settings"],older[-1]["mean"].get("outdoor"),older,key)["estimate"]
                ref=[energy_rate(x,key) for x in older[-24:] if energy_rate(x,key) is not None]
                if pred is not None and len(ref)>=6:
                    errors.append(abs(actual-pred))
                    baseline.append(abs(actual-sum(ref)/len(ref)))
            scores[key]={"paired_hours":len(errors),"mae":round(sum(errors)/len(errors),3) if errors else None,
                "baseline_mae":round(sum(baseline)/len(baseline),3) if baseline else None,"validated":False}
        return {"hour_records":len(all_hours),"balances":balances,"conditional_forecasts":predictions,
                "one_hour_backtest":scores,"alternatives":energy_compare(all_hours,settings),
                "replay":self.replay,"error":self.error,"control":False,
                "fuel_source":"existing_burner_runtime_estimate_not_meter",
                "electric_source":"sampled_whole_home_power_not_heating_only",
                "ecs_electric_source":"sampled_ecs_power","weather_forecast_used":False}



# Experimental adviser, no service calls. Only compare measured configurations.
EXPERIMENT_PARAMS = ("sensor.zone_c_heating_slope","sensor.boiler_max_temp","sensor.trial_valve_band")
EXPERIMENT_REQUIRED = ("sensor.boiler_max_temp","sensor.zone_c_heating_slope","sensor.trial_valve_band",
                       "number.hot_water_temp_day","number.hot_water_temp_night")
def experiment_view(energy, knowledge, now, predictions, rows):
    result={"control":False,"causal":False,"stage":"awaiting_maintenance_marker",
            "baseline_hours":0,"pairs":[],"validated_rooms":0,"recommendation":None,
            "next_action":"Après entretien terminé, enregistrer un événement Maintenance chaudière.",
            "criteria":{"baseline_hours":24,"matched_hours":12,"distinct_days_per_setting":3,
                        "minimum_fuel_saving_fraction":0.05,"max_extra_mean_deficit_c":0.1,
                        "max_hour_mean_deficit_c":0.5,"scope":"chauffage seul; fioul estimé; revue humaine obligatoire"}}
    result["validated_rooms"]=sum(bool(p.get("validated")) for p in predictions.values())
    if energy.error:
        result["stage"]="data_error"
        result["next_action"]="Vérifier l'observation énergétique."
        return result
    marks=[timestamp(e.get("at")) for e in (knowledge or {}).get("events",[])
           if e.get("category")=="maintenance"]
    marks=[t for t in marks if t is not None and t<=now]
    if not marks:
        return result
    since=max(marks)
    result["maintenance_at"]=dt.datetime.fromtimestamp(since,dt.timezone.utc).isoformat()
    settings=(energy.data.get("prev") or {}).get("settings")
    result["current_settings"]=settings
    if not settings or any(settings.get(k) is None for k in EXPERIMENT_REQUIRED):
        result["stage"]="missing_settings"
        result["next_action"]="Attendre des lectures valides des réglages."
        return result
    def eligible(h):
        m=h["mean"]; cov=h["metric_coverage"]
        keys=("outdoor","solar","target","comfort","ecs_pump","ecs_electric_on")
        return (h["settings"] is not None and h["coverage"]>=.95 and energy_rate(h,"fuel_l") is not None
                and all(m.get(k) is not None and cov.get(k,0)>=.95 for k in keys)
                and m["ecs_pump"]==0 and m["ecs_electric_on"]==0)
    hours=[energy_hour_view(h) for h in energy.data["hours"].values()
           if h["hour"]>=since and h["hour"]+3600<=now]
    hours=sorted((h for h in hours if eligible(h)),key=lambda h:h["hour"])
    current=[h for h in hours if h["settings"]==settings]
    result["baseline_hours"]=len(current)
    result["eligible_hours"]=len(hours)
    result["stage"]="collecting_reference" if len(current)<24 else "ready_for_manual_trial"
    result["next_action"]=("Maintenir les réglages; collecter 24 heures admissibles hors recharge ECS."
        if len(current)<24 else "Essai manuel d'un seul paramètre après accord; Wilo en priorité lorsque télémétrie disponible.")
    # Do not conflate historical missing settings with equality; require every setting known
    # except explicitly unverified readbacks, whose equality is still checked.
    for param in EXPERIMENT_PARAMS:
        groups={}
        for h in hours:
            other=h["settings"]
            if any(other.get(k) is None for k in EXPERIMENT_REQUIRED) or other.get(param)==settings.get(param):
                continue
            if {k:v for k,v in other.items() if k!=param}!={k:v for k,v in settings.items() if k!=param}:
                continue
            groups.setdefault(other[param],[]).append(h)
        for alt,arr in groups.items():
            pairs=[]
            available=list(arr)
            for h in current:
                m=h["mean"]
                possible=[b for b in available if hour_distance(h["hour"],b["hour"])<=1
                          and abs(m["outdoor"]-b["mean"]["outdoor"])<=1
                          and abs(m["solar"]-b["mean"]["solar"])<=.1
                          and abs(m["target"]-b["mean"]["target"])<=.3]
                if possible:
                    b=min(possible,key=lambda b:abs(m["outdoor"]-b["mean"]["outdoor"])+hour_distance(h["hour"],b["hour"]))
                    pairs.append((h,b));available.remove(b)
            item={"parameter":param,"current":settings[param],"alternative":alt,
                  "matched_hours":len(pairs),"status":"insufficient_evidence","causal":False}
            if pairs:
                for i,k in enumerate(("current","alternative")):
                    ar=[p[i] for p in pairs]
                    item[k+"_days"]=len({h["hour"]//86400 for h in ar})
                    item[k+"_fuel_l_h"]=round(sum(energy_rate(h,"fuel_l") for h in ar)/len(ar),3)
                    item[k+"_deficit_c"]=round(sum(h["mean"]["comfort"] for h in ar)/len(ar),3)
                    item[k+"_worst_hour_deficit_c"]=max(h["mean"]["comfort"] for h in ar)
                base=item["current_fuel_l_h"]
                item["fuel_saving_fraction"]=round((base-item["alternative_fuel_l_h"])/base,4) if base>0 else None
                if len(pairs)>=12 and min(item["current_days"],item["alternative_days"])>=3:
                    if (item["alternative_deficit_c"]-item["current_deficit_c"]>.1
                        or item["alternative_worst_hour_deficit_c"]>.5):
                        item["status"]="comfort_gate_failed"
                    elif item["fuel_saving_fraction"] is not None and item["fuel_saving_fraction"]>=.05:
                        item["status"]="candidate_for_human_review"
                    else:
                        item["status"]="saving_not_demonstrated"
            result["pairs"].append(item)
    # Only nominate a measured candidate for review, never authorize or apply it.
    candidates=[p for p in result["pairs"] if p["status"]=="candidate_for_human_review"]
    if candidates and len(current)>=24:
        result["stage"]="candidate_review"
        result["recommendation"]=max(candidates,key=lambda p:p["fuel_saving_fraction"])
        result["next_action"]="Examiner le résultat et répéter l'essai inverse avant toute validation."
    return result



# Autonomous local diagnosis, independent of experiment readiness.
# Findings are measured observations, hypotheses, and proposed manual checks,
# never equipment commands. The thresholds below are screening heuristics.
def diagnostic_view(journal, now, rows, predictions, shadow_preds):
    result={"control":False,"causal":False,"window_hours":24,"findings":[],
            "next_action":None,"status":"ok","generated_at":dt.datetime.fromtimestamp(now,dt.timezone.utc).isoformat(),
            "fuel_source":"burner command; not verified flame or metered liters"}
    if journal.error:
        result["status"]="data_error"
        return result
    seq=[s for s in journal.data["samples"] if now-86400<=s["t"]<=now]
    findings=result["findings"]
    def finding(code,priority,title,evidence,hypothesis,action,limit):
        findings.append({"id":code,"priority":priority,"title":title,"evidence":evidence,
                         "hypothesis":hypothesis,"next_action":action,"limitations":limit})
    # Only minute-resolution adjacent samples, no fabricated transitions across gaps.
    coverage=0.
    cycles=[]
    active=None
    rates={k:{"seconds":0.,"delta":0.,"segments":0,"unknown_electric_seconds":0.}
           for k in ("primary_35_45","primary_48_50","electric_50_55")}
    deltas=[]
    for a,b in zip(seq,seq[1:]):
        sec=b["t"]-a["t"]
        if not 0<sec<=95:
            active=None
            continue
        coverage+=sec
        p,q=a.get("burner1"),b.get("burner1")
        if p==0 and q==1:
            active={"start":b["t"],"flags":[b.get("ecs_pump")]}
        elif p==1 and q==1 and active is not None:
            active["flags"].append(b.get("ecs_pump"))
        elif p==1 and q==0:
            if active is not None:
                flags=set(active["flags"])
                cycles.append({"minutes":(b["t"]-active["start"])/60,
                               "context":"ecs" if flags=={1} else "no_ecs" if flags=={0} else "mixed_or_unknown"})
            active=None
        elif p is None or q is None or p==0:
            active=None
        x,y=a.get("ecs"),b.get("ecs")
        if x is not None and y is not None and -.5<= (y-x)*60/sec <=2:
            mid=(x+y)/2
            both_pump=a.get("ecs_pump")==b.get("ecs_pump")==1
            both_off=a.get("ecs_pump")==b.get("ecs_pump")==0
            watts=[a.get("ecs_watts"),b.get("ecs_watts")]
            electric=all(w is not None and w>=1000 for w in watts)
            explicit_on=1 in (a.get("ecs_electric_on"),b.get("ecs_electric_on"))
            known_off=all(w is not None and w<100 for w in watts) or a.get("ecs_electric_on")==b.get("ecs_electric_on")==0
            k=None
            if both_pump and not electric and not explicit_on:
                if 35<=x<=45 and 35<=y<=45: k="primary_35_45"
                elif 48<=x<=50 and 48<=y<=50: k="primary_48_50"
            elif both_off and electric and 50<=x<=55 and 50<=y<=55:
                k="electric_50_55"
            if k:
                r=rates[k]
                r["seconds"]+=sec
                r["delta"]+=y-x
                r["segments"]+=1
                if k.startswith("primary") and not known_off:
                    r["unknown_electric_seconds"]+=sec
        if a["t"]>=now-3600 and a.get("c_pump")==1 and a.get("ecs_pump")==0:
            dep,ret=a.get("shelly_depart"),a.get("shelly_return")
            if dep is not None and ret is not None and 0<=dep-ret<=35:
                deltas.append((dep-ret,sec))
    result["minute_coverage_fraction"]=round(min(1,coverage/86400),3)
    result["cycles"]={}
    for k in ("ecs","no_ecs","mixed_or_unknown"):
        ar=[c["minutes"] for c in cycles if c["context"]==k]
        result["cycles"][k]={"count":len(ar),"mean_minutes":round(sum(ar)/len(ar),2) if ar else None,
                             "short_le_4min":sum(v<=4 for v in ar)}
    short=sum(c["minutes"]<=4 for c in cycles)
    if len(cycles)>=8 and short/len(cycles)>=.4:
        finding("burner_short_cycles",2,"Cycles de commande brûleur courts",
                {"complete_sampled_cycles":len(cycles),"short_le_4min":short,"by_ecs_context":result["cycles"]},
                "La faible durée peut refléter un excès de puissance instantanée, une demande intermittente ou une limite d'échange.",
                "Comparer les cycles en ECS et hors ECS après entretien; ne pas modifier la temporisation sur ce seul constat.",
                "Échantillonnage minute, transitions approximatives; commande de brûleur et non flamme. Un cycle court n'établit pas une perte de rendement.")
    result["ecs_rates"]={}
    for k,r in rates.items():
        result["ecs_rates"][k]={"minutes":round(r["seconds"]/60,1),
            "c_per_hour":round(r["delta"]*3600/r["seconds"],2) if r["seconds"]>=600 else None,
            "unknown_electric_minutes":round(r["unknown_electric_seconds"]/60,1)}
    low=result["ecs_rates"]["primary_35_45"]["c_per_hour"]
    high=result["ecs_rates"]["primary_48_50"]["c_per_hour"]
    if low is not None and high is not None and low>0 and 0<=high<=low*.65:
        finding("ecs_transfer_slowdown",1,"Ralentissement de la recharge ECS en fin de chauffe",
                result["ecs_rates"],
                "Écart de température primaire/ballon décroissant, débit primaire faible, vanne ou échangeur entartré: hypothèses concurrentes.",
                "Relever départ et retour du serpentin vers 35, 45 et 50 °C en charge; comparer ensuite avec la phase électrique.",
                "Vitesse au niveau de la sonde, pas puissance totale du ballon. Puisages, stratification et absence de mesure primaire limitent le diagnostic. Résistance parfois non confirmée arrêtée.")
    valid_sec=sum(t for _,t in deltas)
    if valid_sec>=1800:
        mean=sum(v*t for v,t in deltas)/valid_sec
        result["hydraulic"]={"mean_delta_c":round(mean,2),"observed_minutes":round(valid_sec/60,1)}
        if mean<4:
            finding("hydraulic_low_delta",3,"Faible écart départ-retour circuit C",
                    result["hydraulic"],
                    "Débit élevé relativement à la charge ou faible demande thermique; un débit excessif n'est pas démontré.",
                    "Attendre la télémétrie Wilo puis comparer deux réglages à demande comparable.",
                    "Sans débit mesuré, impossible de calculer la puissance thermique ou de chiffrer un gain.")
    else:
        result["hydraulic"]={"observed_minutes":round(valid_sec/60,1),"mean_delta_c":None}
    # Explicitly explain model input blockers instead of a silent empty prediction.
    blockers=[]
    for eid,lo,hi in (("sensor.ext_temp",-40,55),("sensor.zone_c_departure_temp",0,100)):
        if value(rows,eid,lo,hi,1800) is None:
            blockers.append({"entity_id":eid,"quality":rows.get(eid,{}).get("q"),"age_seconds":rows.get(eid,{}).get("age")})
    for eid in ("binary_sensor.zone_c_pump","binary_sensor.hot_water_pump"):
        rr=rows.get(eid,{})
        if rr.get("q")!="ok" or rr.get("s") not in ("on","off") or rr.get("age") is None or rr["age"]>1800:
            blockers.append({"entity_id":eid,"quality":rr.get("q"),"age_seconds":rr.get("age")})
    result["advanced_model"]={"predictions":len(shadow_preds),"input_blockers":blockers}
    if not shadow_preds and blockers:
        finding("advanced_model_inputs",1,"Modèle thermique avancé bloqué par ses entrées",
                result["advanced_model"],
                "Les états stables peuvent ne pas être rafraîchis par MQTT; leur ancienneté ne prouve pas une panne physique.",
                "Vérifier le heartbeat de la passerelle et la sémantique de last_reported; conserver les contrôles de fraîcheur.",
                "Ne pas remplacer une mesure absente par zéro ni considérer un état ancien comme frais.")
    evaluated=[p for p in predictions.values() if p.get("samples",0)>=30 and p.get("mae") is not None and p.get("baseline_mae") is not None]
    result["prediction_score"]={"rooms_evaluated":len(evaluated),
        "better_than_constant":sum(p["mae"]<p["baseline_mae"] for p in evaluated)}
    if len(evaluated)>=4 and result["prediction_score"]["better_than_constant"]<len(evaluated)*.7:
        finding("prediction_skill",3,"Prévisions encore proches du modèle constant",
                result["prediction_score"],
                "Le modèle linéaire de 30 minutes ne distingue pas encore suffisamment les effets de commande et l'inertie.",
                "Évaluer un modèle dynamique à plusieurs horizons sur les mêmes observations, avant simulation des réglages.",
                "Aucun scénario contrefactuel fiable ni économie prédite à ce stade.")
    findings.sort(key=lambda f:(f["priority"],f["id"]))
    result["next_action"]=findings[0]["next_action"] if findings else "Poursuivre les observations; aucune anomalie confirmée par ces règles."
    return result



# Historical learning is an isolated candidate, never a replacement of live models.
REPLAY_DAYS=14
REPLAY_BYTES=128*1024**2
REPLAY_LIMIT=20000
REPLAY_CORE=("sensor.ext_temp","sensor.zone_c_departure_temp","sensor.boiler_temp",
             "binary_sensor.zone_c_pump","binary_sensor.hot_water_pump")
def replay_input(rows,now,allow_inferred):
    # Do not alter original archive records, or override an explicit invalid proof.
    out=dict(rows)
    if DIEMATIC_PROOF in rows:
        return out,False
    # Before the new heartbeat, a recently changing sibling is circumstantial
    # evidence of a live shared Modbus link, not proof of every stable value.
    # Keep these candidates separate and test against subsequent confirmed data.
    recent=sum(value(rows,k,-40,120,300) is not None for k in
               ("sensor.zone_c_departure_temp","sensor.boiler_temp","sensor.ext_temp"))
    inferred=False
    for k in REPLAY_CORE:
        r=rows.get(k)
        if not r or r.get("q")!="ok":
            continue
        age=number(r.get("age"))
        if age is None or age< -5 or age>1800:
            rr=dict(r)
            if allow_inferred and recent>=2 and age is not None and 0<=age<=86400:
                rr["age"]=0
                rr["freshness_source"]="historical_corroboration_not_proof"
                inferred=True
            else:
                rr["q"]="old_report"
            out[k]=rr
    return out,inferred

def replay_summary(model):
    return {"evaluations":sum(m["n"] for m in model.rooms.values()),
            "rooms":sum(m["n"]>0 for m in model.rooms.values()),
            "room_scores":{k:{"n":m["n"],"mae":round(m["ae"]/m["n"],3),
                 "baseline_mae":round(m["baseline_ae"]/m["n"],3)}
                 for k,m in model.rooms.items() if m["n"]}}


# Direct long-horizon forecasts: only information available at issue time.
# No recursive extrapolation, future temperatures, or assumed future actuator commands.
LONG_HOURS=(1,3,6)
LONG_WIDTH=19
LONG_STRIDE=1800
LONG_GAP=180
LONG_LIMIT={1:3.,3:5.,6:8.}
LONG_SETTINGS=("sensor.zone_c_heating_slope","sensor.boiler_max_temp",
               "sensor.trial_valve_band","number.hot_water_temp_day","number.hot_water_temp_night")

class LongHorizon:
    """Per-room direct models, evaluated before updating on their actual outcomes.
    Anchors every 30 min; overlapping windows are explicitly not independent trials.
    Ordinary thermostat schedule changes are allowed; known physical setting changes
    invalidate pending comparisons. Persist only learned weights and scores, not pending forecasts.
    """
    def __init__(self,saved=None):
        self.rooms=saved if isinstance(saved,dict) else {}
        self.pending={}
        self.trends={}
        self.last=None
        self.settings={}
        self.last_anchor=None
    def reset_pending(self):
        self.pending.clear()
        self.trends.clear()
        self.last_anchor=None
        self.last=None
    def observe(self,now,rows,profiles,base=None):
        if self.last is not None and not 0<now-self.last<=LONG_GAP:
            self.reset_pending()
        self.last=now
        settings={k:rows[k]["s"] for k in LONG_SETTINGS if k in rows and rows[k].get("q")=="ok"
                  and number(rows[k].get("s")) is not None}
        if any(k in self.settings and self.settings[k]!=v for k,v in settings.items()):
            self.reset_pending()
            self.last=now
        self.settings.update(settings)
        base=features(rows) if base is None else base
        # Forecast issuance needs the thermal inputs; a later outcome needs only
        # the measured room temperature, not future outdoor or pump observations.
        adv=thermal.thermal_features(rows,base,profiles)
        sun=thermal.solar_context(rows)
        day_phase=2*math.pi*(now%86400)/86400
        day=dt.datetime.fromtimestamp(now,dt.timezone.utc).weekday()
        elev=sun.get("elevation")
        cloud=sun.get("cloud_coverage")
        sunlight=max(0.,math.sin(math.radians(elev)))*(1-cloud/100) if elev is not None and cloud is not None else 0.
        sun_known=float(elev is not None and cloud is not None)
        issue=self.last_anchor is None or now-self.last_anchor>=LONG_STRIDE-1
        if issue:self.last_anchor=now
        result={}
        for eid,profile in profiles.items():
            rr=rows.get(eid,{})
            t=number(rr.get("a",{}).get("current_temperature"))
            valid=rr.get("q")=="ok" and t is not None and 5<=t<=35
            if not valid:
                self.pending.pop(eid,None)
                self.trends.pop(eid,None)
                continue
            trend=self.trends.setdefault(eid,[])
            if trend and abs(t-trend[-1][1])>1.5:
                self.pending.pop(eid,None)
                trend.clear()
            trend.append((now,t))
            while len(trend)>1 and trend[1][0]<=now-1800:
                trend.pop(0)
            past=trend[0]
            has_trend=1200<=now-past[0]<=2100
            rate=max(-2.,min(2.,(t-past[1])*1800/(now-past[0])))/2 if has_trend else 0.
            sig=thermal.signature(profile)
            room=self.rooms.get(eid)
            if not room or room.get("signature")!=sig:
                room=self.rooms[eid]={"signature":sig,"horizons":{}}
                self.pending.pop(eid,None)
            pending=self.pending.setdefault(eid,[])
            # Score predictions made strictly in the past, then train.  A current
            # model prediction never overwrites an existing forecast at its origin.
            remain=[]
            for p in pending:
                h=p["h"]
                age=now-p["t"]
                if age<h*3600:
                    remain.append(p)
                    continue
                if age>h*3600+LONG_GAP: continue
                m=room["horizons"][str(h)]
                y=t-p["temp"]
                if abs(y)>LONG_LIMIT[h]: continue
                err=y-p["delta"]
                m["n"]+=1
                m["ae"]+=abs(err)
                m["baseline_ae"]+=abs(y)
                m["bias"]+=err
                m["trend_ae"]+=abs(y-p["trend_delta"])
                if p["target"] is not None:
                    m["comfort_n"]+=1
                    m["comfort_ae"]+=abs(max(0,p["target"]-t)-max(0,p["target"]-p["temp"]-p["delta"]))
                # Non-overlapping origins separately quantify independent time windows
                # within one room; not claimed to be independent weather trials.
                if m["last_independent"] is None or p["t"]-m["last_independent"]>=h*3600:
                    m["independent_n"]+=1
                    m["independent_ae"]+=abs(err)
                    m["independent_baseline_ae"]+=abs(y)
                    m["last_independent"]=p["t"]
                norm=.5+sum(z*z for z in p["x"])
                m["w"]=[max(-8.,min(8.,w+.22*err*z/norm)) for w,z in zip(m["w"],p["x"])]
            self.pending[eid]=remain
            if eid not in base:
                continue
            bt,target,bx=base[eid]
            if abs(bt-t)>.1:
                continue
            v=adv.get(eid)
            # Optional physical terms have explicit availability flags. They never
            # silently substitute a guessed measured solar gain or radiator output.
            optional=[v[2][i] for i in (2,3,7,8,9)] if v else [0.]*5
            x=list(bx)+[rate,float(has_trend),math.sin(day_phase),math.cos(day_phase),
                        float(day>=5),sunlight,sun_known]+optional+[float(v is not None)]
            if len(x)!=LONG_WIDTH: raise ValueError("long forecast feature width")
            out={}
            for h in LONG_HOURS:
                key=str(h)
                m=room["horizons"].setdefault(key,{"w":[0.]*LONG_WIDTH,"n":0,"ae":0.,"baseline_ae":0.,
                    "trend_ae":0.,"bias":0.,"comfort_n":0,"comfort_ae":0.,
                    "independent_n":0,"independent_ae":0.,"independent_baseline_ae":0.,"last_independent":None,
                    "historical_n":0})
                delta=max(-LONG_LIMIT[h],min(LONG_LIMIT[h],sum(w*z for w,z in zip(m["w"],x))))
                trend_delta=max(-LONG_LIMIT[h],min(LONG_LIMIT[h],rate*4*h)) if has_trend else 0.
                if issue:
                    self.pending[eid].append({"h":h,"t":now,"temp":t,"target":target,"x":x,
                                              "delta":delta,"trend_delta":trend_delta})
                n=m["n"]; independent=m["independent_n"]
                out[key]={"prediction_c":round(t+delta,2),"delta_c":round(delta,2),
                          "samples":n,"historical_samples":m.get("historical_n",0),
                          "mae":round(m["ae"]/n,3) if n else None,
                          "baseline_mae":round(m["baseline_ae"]/n,3) if n else None,
                          "trend_baseline_mae":round(m["trend_ae"]/n,3) if n else None,
                          "bias_actual_minus_predicted":round(m["bias"]/n,3) if n else None,
                          "nonoverlapping_samples":independent,
                          "nonoverlapping_mae":round(m["independent_ae"]/independent,3) if independent else None,
                          "nonoverlapping_baseline_mae":round(m["independent_baseline_ae"]/independent,3) if independent else None,
                          "trained":n+m.get("historical_n",0)>=5,"validated":False}
            result[eid]={"temperature":round(t,2),"target_now":target,"horizons":out,
                         "condition":"current observations and learned time patterns; not a future schedule or weather simulation"}
        return result

    def summary(self):
        out={}
        for h in LONG_HOURS:
            ms=[r["horizons"][str(h)] for r in self.rooms.values() if str(h) in r["horizons"]]
            n=sum(m["n"] for m in ms)
            independent=sum(m["independent_n"] for m in ms)
            out[str(h)]={"evaluations":n,"nonoverlapping_room_windows":independent,
                        "rooms_scored":sum(m["n"]>0 for m in ms),
                        "rooms_better_than_constant":sum(m["n"]>0 and m["ae"]<m["baseline_ae"] for m in ms),
                        "mae":round(sum(m["ae"] for m in ms)/n,3) if n else None,
                        "baseline_mae":round(sum(m["baseline_ae"] for m in ms)/n,3) if n else None,
                        "trend_baseline_mae":round(sum(m["trend_ae"] for m in ms)/n,3) if n else None,
                        "nonoverlapping_mae":round(sum(m["independent_ae"] for m in ms)/independent,3) if independent else None,
                        "nonoverlapping_baseline_mae":round(sum(m["independent_baseline_ae"] for m in ms)/independent,3) if independent else None}
        return out

def seed_long(rooms):
    # Historical weights carry forward, historical prediction errors do not.
    out={}
    for eid,r in rooms.items():
        hs={}
        for h,m in r["horizons"].items():
            if h not in ("1","3","6") or len(m.get("w",[]))!=LONG_WIDTH or m["n"]<5:continue
            hs[h]={"w":list(m["w"]),"historical_n":m["n"],"n":0,"ae":0.,"baseline_ae":0.,
                   "trend_ae":0.,"bias":0.,"comfort_n":0,"comfort_ae":0.,
                   "independent_n":0,"independent_ae":0.,"independent_baseline_ae":0.,"last_independent":None}
        if hs:out[eid]={"signature":r["signature"],"horizons":hs}
    return out

def load_long_live(root):
    path=root/"long_horizon_live.json"
    try:
        d=json.loads(path.read_text())
        if d.get("schema")==1 and d.get("models"):
            return {k:LongHorizon(v) for k,v in d["models"].items()}
    except (OSError,ValueError,TypeError,KeyError):pass
    try:
        d=json.loads((root/"history_replay.json").read_text())
        models={k:LongHorizon(seed_long(v["long_horizon"])) for k,v in d["models"].items()
                if k in ("archive_inferred","recorder_inferred") and "long_horizon" in v}
        models["live_only"]=LongHorizon()
        return models
    except (OSError,ValueError,TypeError,KeyError):
        return {"live_only":LongHorizon()}


class ReplayCandidate:
    def __init__(self,profiles):
        self.base=Learner()
        self.thermal=thermal.Shadow()
        self.solar=thermal.Shadow()
        self.long_horizon=LongHorizon()
        self.profiles=profiles
        self.base_profiles={k:{a:b for a,b in p.items() if a not in ("solar_surfaces","solar_cover_memory")} for k,p in profiles.items()}
        self.solar_profiles={k:p for k,p in profiles.items() if p.get("solar_surfaces")}
        self.first=None
        self.last=None
        self.samples=0
        self.inferred=0
        self.settings=None
    def observe(self,t,rows,allow_inferred):
        if self.last is not None and t<=self.last:
            return
        rows,inferred=replay_input(rows,t,allow_inferred)
        settings=tuple(rows.get(k,{}).get("s") for k in WATCH_SETTINGS)
        if self.settings!=settings:
            for m in (self.base,self.thermal,self.solar):
                m.reset_pending()
        self.settings=settings
        self.first=t if self.first is None else self.first
        self.last=t
        self.samples+=1
        self.inferred+=int(inferred)
        p=self.base.observe(t,rows)
        f=features(rows)
        q=self.thermal.observe(t,rows,f,self.base_profiles,p)
        self.solar.observe(t,rows,f,self.solar_profiles,q)
        self.long_horizon.observe(t,rows,self.profiles,f)
    def report(self):
        return {"snapshots":self.samples,"inferred_snapshots":self.inferred,
                "first":dt.datetime.fromtimestamp(self.first,dt.timezone.utc).isoformat() if self.first is not None else None,
                "last":dt.datetime.fromtimestamp(self.last,dt.timezone.utc).isoformat() if self.last is not None else None,
                "base":replay_summary(self.base),"thermal":replay_summary(self.thermal),"solar":replay_summary(self.solar),
                "long_horizon":self.long_horizon.summary()}
    def weights(self):
        return {"base":self.base.rooms,"thermal":self.thermal.rooms,"solar":self.solar.rooms,
                "long_horizon":self.long_horizon.rooms}

def replay_entity_ids(profiles):
    ids=set(REPLAY_CORE)|set(WATCH_SETTINGS)|{DIEMATIC_PROOF,"sun.sun","weather.forecast_maison"}
    for room,p in profiles.items():
        ids.add(room)
        for field in ("neighbors","air_conditioners","covers","solar_cover_memory"):
            ids.update(p.get(field,[]))
        if p.get("attic"): ids.add(p["attic"])
        for surf in p.get("solar_surfaces",[]):
            if surf.get("cover"): ids.add(surf["cover"])
    return sorted(ids)

def history_batch(start,end,ids):
    # Query only the local HA recorder; no direct integration or external calls.
    from urllib.parse import urlencode,quote
    a=dt.datetime.fromtimestamp(start,dt.timezone.utc).isoformat()
    b=dt.datetime.fromtimestamp(end,dt.timezone.utc).isoformat()
    url="http://supervisor/core/api/history/period/"+quote(a,safe="")+ "?" +urlencode({
         "end_time":b,"filter_entity_id":",".join(ids)})
    req=urllib.request.Request(url,headers={"Authorization":"Bearer "+os.environ["SUPERVISOR_TOKEN"]},method="GET")
    with urllib.request.urlopen(req,timeout=35) as resp:
        raw=resp.read(24*1024**2+1)
    if len(raw)>24*1024**2:
        raise ValueError("historical response exceeds budget")
    data=json.loads(raw)
    if not isinstance(data,list):
        raise ValueError("historical response not a list")
    events=[]
    for group in data:
        if not isinstance(group,list): continue
        for event in group:
            if not isinstance(event,dict) or event.get("entity_id") not in ids:
                continue
            t=timestamp(event.get("last_updated") or event.get("last_changed"))
            if t is not None and t<end:
                events.append((t,event))
    events.sort(key=lambda x:x[0])
    return events

def history_snapshots(events,start,end):
    # Reconstruct only forward from a past state, never interpolate future
    # temperatures. Discard synthetic initial freshness at query boundaries.
    latest={}
    pos=0
    for t in range(int(math.ceil(start/120)*120),int(end),120):
        while pos<len(events) and events[pos][0]<=t:
            stamp,event=events[pos]
            if stamp<=start+1:
                event=dict(event)
                # HA may supply a state at the boundary with synthetic timestamp.
                changed=timestamp(event.get("last_changed"))
                old=min(stamp,changed) if changed is not None and changed<start-1 else start-1801
                event["last_reported"]=dt.datetime.fromtimestamp(old,dt.timezone.utc).isoformat()
            latest[event["entity_id"]]=event
            pos+=1
        yield t,clean(list(latest.values()),t)

def historical_worker(root,profiles,cutoff):
    candidates={k:ReplayCandidate(profiles) for k in ("archive_strict","archive_inferred","recorder_inferred")}
    report={"status":"running","control":False,"sources":{},"archive_files":0,
            "archive_errors":0,"recorder_days":0,"recorder_errors":0,"budget_limited":False,
            "scope":"historical candidates only; inferred data unverified; live models unchanged",
            "profile_assumption":"current room profiles applied retrospectively"}
    try:
        # Process closed hour files, chronological merge of boots within each hour.
        closed=int(cutoff//3600)*3600
        groups={}
        budget=REPLAY_BYTES
        for p in sorted(root.glob("obs-*.jsonl.gz"),reverse=True):
            try:
                hour=dt.datetime.strptime(p.name[4:15],"%Y%m%d-%H").replace(tzinfo=dt.timezone.utc).timestamp()
                if not closed-REPLAY_DAYS*86400<=hour<closed: continue
                size=p.stat().st_size
                if size>budget:
                    report["budget_limited"]=True
                    break
                budget-=size
                groups.setdefault(hour,[]).append(p)
            except (ValueError,OSError):
                report["archive_errors"]+=1
        ids=set(replay_entity_ids(profiles))
        for hour,paths in sorted(groups.items()):
            batch=[]
            for p in paths:
                try:
                    with gzip.open(p,"rt",encoding="utf-8") as f:
                        for line in f:
                            row=json.loads(line)
                            t=number(row.get("ts"))
                            if t is not None and hour<=t<hour+3600 and isinstance(row.get("entities"),dict):
                                batch.append((t,{k:v for k,v in row["entities"].items() if k in ids}))
                    report["archive_files"]+=1
                except (OSError,EOFError,ValueError,UnicodeError):
                    report["archive_errors"]+=1
            for t,rows in sorted(batch,key=lambda x:x[0]):
                for key,allow in (("archive_strict",False),("archive_inferred",True)):
                    candidates[key].observe(t,rows,allow)
            if candidates["archive_strict"].samples>=REPLAY_LIMIT:
                report["budget_limited"]=True
                break
            time.sleep(.03)
        report["sources"]={k:v.report() for k,v in candidates.items()}
        update_status(history_replay=dict(report))
        # Recorder history only before earliest replayed archive, so no overlap
        # with those snapshots. Bounded 24h batches and a separate candidate.
        first=candidates["archive_strict"].first
        end=int(first if first is not None else closed)
        start=max(end-REPLAY_DAYS*86400,int(cutoff)-REPLAY_DAYS*86400)
        for a in range(start,end,86400):
            b=min(a+86400,end)
            try:
                events=history_batch(a,b,sorted(ids))
                for t,rows in history_snapshots(events,a,b):
                    candidates["recorder_inferred"].observe(t,rows,True)
                report["recorder_days"]+=1
            except Exception as exc:
                report["recorder_errors"]+=1
                report["last_recorder_error"]=type(exc).__name__
                LOG.warning("Rejeu historique HA: %s",type(exc).__name__)
            report["sources"]={k:v.report() for k,v in candidates.items()}
            update_status(history_replay=dict(report))
            time.sleep(.15)
        report["status"]="complete" if not report["recorder_errors"] and not report["archive_errors"] and not report["budget_limited"] else "partial"
        # Never replace existing model.json or thermal_shadow.json.
        atomic_json(root/"history_replay.json",{"schema":1,"report":report,
                    "models":{k:v.weights() for k,v in candidates.items()}})
        LOG.info("Rejeu thermique: %s fichiers, %s lots HA, %s",report["archive_files"],report["recorder_days"],report["status"])
    except Exception as exc:
        report["status"]="error"
        report["error"]=type(exc).__name__
        LOG.warning("Rejeu thermique: %s",type(exc).__name__)
    update_status(history_replay=dict(report))

def load_replay_validators(root):
    try:
        data=json.loads((root/"history_replay.json").read_text())
        if data.get("schema")!=1: return {}
        validators={}
        for key,group in data["models"].items():
            trained=group["thermal"]
            # Reuse weights, reset errors and counts for genuinely future scoring.
            rooms={k:{"signature":m["signature"],"w":list(m["w"]),"n":0,"ae":0.,"baseline_ae":0.,
                     "legacy_ae":0.,"paired_n":0,"paired_ae":0.}
                   for k,m in trained.items() if m["n"]>=5 and len(m["w"])==thermal.N_FEATURES}
            if rooms: validators[key]=thermal.Shadow(rooms)
        return validators
    except (OSError,ValueError,TypeError,KeyError):
        return {}


def update_status(**kwargs):
    with LOCK:
        STATUS.update(kwargs)


# Human annotations are descriptive only; never execute notes or replace raw states.
KNOWLEDGE_LOCK = threading.Lock()
KNOWLEDGE = {"schema":1,"entities":{},"events":[]}
PROFILES = {"schema":1,"rooms":{}}
CATALOG = {}
CSRF = uuid.uuid4().hex + uuid.uuid4().hex
ROLES = {"chauffage","ecs","energie","meteo","hydraulique","presence","ouvrants",
         "piscine","recharge","climatisation","reseau","autre","ignore","incertain"}
EVENT_TYPES = {"rideaux","invites","cheminee","reglage","capteur","autre","maintenance"}

def validate_knowledge(payload, catalog, current, now):
    if not isinstance(payload,dict):
        raise ValueError("Objet JSON attendu")
    result = {"schema":1,"entities":dict(current["entities"]),"events":list(current["events"])}
    kind = payload.get("kind")
    if kind == "entity":
        eid, role, note = payload.get("entity_id"), payload.get("role"), payload.get("note","")
        if not isinstance(eid,str) or eid not in catalog or eid.split(".",1)[0] in PRIVATE:
            raise ValueError("Entité inconnue ou privée")
        if not isinstance(role,str) or role not in ROLES or not isinstance(note,str) or len(note)>1000:
            raise ValueError("Rôle ou note invalide")
        if len(result["entities"])>=3000 and eid not in result["entities"]:
            raise ValueError("Limite des annotations atteinte")
        result["entities"][eid]={"role":role,"note":note.strip(),"updated_at":now}
    elif kind == "event":
        category,note = payload.get("category"),payload.get("note")
        if not isinstance(category,str) or category not in EVENT_TYPES or not isinstance(note,str) or not note.strip() or len(note)>1000:
            raise ValueError("Catégorie ou description invalide")
        if len(result["events"])>=10000:
            raise ValueError("Limite du journal atteinte")
        result["events"].append({"id":uuid.uuid4().hex,"category":category,"note":note.strip(),"at":now})
    elif kind == "remove":
        eid=payload.get("entity_id")
        if not isinstance(eid,str) or eid not in result["entities"]:
            raise ValueError("Annotation inexistante")
        del result["entities"][eid]
    elif kind == "remove_event":
        event_id=payload.get("id")
        if not isinstance(event_id,str) or not any(e.get("id")==event_id for e in result["events"]):
            raise ValueError("Événement inexistant")
        result["events"]=[e for e in result["events"] if e.get("id")!=event_id]
    else:
        raise ValueError("Action inconnue")
    return result

def load_knowledge(path):
    try:
        data=json.loads(path.read_text())
        if (data.get("schema")!=1 or not isinstance(data.get("entities"),dict)
            or not isinstance(data.get("events"),list)
            or len(data["entities"])>3000 or len(data["events"])>10000
            or not all(isinstance(v,dict) and isinstance(v.get("role"),str)
                       and v["role"] in ROLES and isinstance(v.get("note"),str)
                       for v in data["entities"].values())
            or not all(isinstance(v,dict) and isinstance(v.get("note"),str)
                       and isinstance(v.get("id"),str) for v in data["events"])):
            raise ValueError("schema")
        return data
    except FileNotFoundError:
        return {"schema":1,"entities":{},"events":[]}
    except Exception:
        LOG.warning("Mémoire humaine illisible; écriture bloquée pour préserver le fichier")
        return None

def suggest_role(eid,r):
    """Conservative, descriptive suggestions only; not equipment diagnosis."""
    domain,name=eid.split(".",1)
    a=r.get("a",{})
    unit=a.get("unit_of_measurement")
    dc=a.get("device_class")
    def has(*words):
        return any(w in name for w in words)
    def suggestion(role,note):
        return {"role":role,"note":note,"source":"automatic_rule"}
    if has("frost_protection","protection_contre_le_gel","antiice"):
        return suggestion("chauffage","Protection hors gel ou seuil associé. Un état inconnu ne signifie pas que la protection est désactivée.")
    if has("overheat_protection","protection_contre_la_surchauffe"):
        return suggestion("chauffage","Protection contre la surchauffe ou seuil associé. État physique non confirmé.")
    if domain=="cover":
        return suggestion("ouvrants","Volet, store ou autre ouvrant. Un état inconnu ne confirme ni position ni fermeture.")
    if has("hot_water","ecs_","ballon_ecs","eau_chaude"):
        return suggestion("ecs","Entité liée à l'eau chaude sanitaire. Mesure ou commande à distinguer selon son type.")
    if has("fioul","linky","tempo","ecojoko","consommation","energie","energy","puissance","power"):
        return suggestion("energie","Entité énergétique probable. Ne pas additionner sans vérifier les doublons, les unités et le périmètre.")
    if has("wilo","zone_c_pump","pompe_circuit","delta_t","chauffage_c_melange"):
        return suggestion("hydraulique","Entité liée au circuit hydraulique ou à sa régulation. Une valeur absente ne vaut pas zéro.")
    if has("diematic","zone_a_","zone_b_","zone_c_","chauffage_c","trial_boiler","burner","bruleur","mode_vacances"):
        return suggestion("chauffage","Paramètre ou état de régulation du chauffage probable. Usage exact à confirmer si nécessaire.")
    if has("pac_piscine","filtration_piscine","pompe_piscine"):
        return suggestion("piscine","Équipement lié à la piscine.")
    if has("g6_","g6bullet") and has("lux_trigger","plage_dynamique","infrared","disk_write"):
        return suggestion("autre","Réglage ou diagnostic de caméra, sans usage thermique direct identifié.")
    if has("wall_connector","wallconnector","tesla_charg"):
        return suggestion("recharge","Équipement ou donnée de recharge électrique probable.")
    if has("wifi","wi_fi","rssi","signal_strength","uptime","firmware","ip_address"):
        return suggestion("reseau","Information de connectivité ou diagnostic technique probable.")
    if domain=="weather" or has("weather","meteo","ext_temp","outdoor_temperature"):
        return suggestion("meteo","Donnée météorologique ou température extérieure probable.")
    if dc in ("energy","power","current","voltage") or unit in ("kWh","Wh","W","kW","A","V"):
        return suggestion("energie","Grandeur électrique selon l'unité ou la classe Home Assistant. Source et périmètre à vérifier.")
    return None

def make_catalog(rows):
    # Never retain arbitrary raw strings, GPS, attributes or secret text.
    return {eid:{"quality":r["q"],"state":r["s"],"age":r["age"],
                 "unit":r["a"].get("unit_of_measurement"),"suggestion":suggest_role(eid,r)}
            for eid,r in rows.items() if eid.split(".",1)[0] not in PRIVATE}

def knowledge_view():
    with KNOWLEDGE_LOCK:
        current=KNOWLEDGE or {"entities":{},"events":[]}
        return {"writable":KNOWLEDGE is not None,"csrf":CSRF,
                "catalog":CATALOG,"annotations":current["entities"],
                "events":current["events"][-100:],"event_count":len(current["events"])}

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/":
            body = Path(__file__).with_name("dashboard.html").read_bytes()
            content_type = "text/html; charset=utf-8"
        elif path == "/api/thermal/profiles":
            with KNOWLEDGE_LOCK:
                body=json.dumps({"writable":PROFILES is not None,"profiles":PROFILES},ensure_ascii=False,allow_nan=False).encode()
            content_type = "application/json; charset=utf-8"
        elif path == "/api/knowledge/session":
            with KNOWLEDGE_LOCK:
                body=json.dumps({"writable":KNOWLEDGE is not None,"csrf":CSRF}).encode()
            content_type = "application/json; charset=utf-8"
        elif path == "/api/knowledge/entity":
            from urllib.parse import urlsplit, parse_qs
            eid=parse_qs(urlsplit(self.path).query).get("id",[""])[0]
            with KNOWLEDGE_LOCK:
                body=json.dumps({"entity_id":eid,"observed":eid in CATALOG,
                    "annotation":(KNOWLEDGE or {}).get("entities",{}).get(eid)},ensure_ascii=False).encode()
            content_type = "application/json; charset=utf-8"
        elif path == "/api/knowledge/summary":
            with KNOWLEDGE_LOCK:
                annotations=(KNOWLEDGE or {}).get("entities",{})
                issues={k:v for k,v in CATALOG.items() if v["quality"]!="ok"}
                body=json.dumps({"issues":len(issues),
                    "suggested":sum(bool(v.get("suggestion")) for v in issues.values()),
                    "needs_review":sum(not v.get("suggestion") and k not in annotations for k,v in issues.items()),
                    "annotated":len(annotations)},ensure_ascii=False).encode()
            content_type = "application/json; charset=utf-8"
        elif path == "/api/knowledge":
            body = json.dumps(knowledge_view(),ensure_ascii=False,allow_nan=False).encode()
            content_type = "application/json; charset=utf-8"
        elif path in ("/health", "/api/status"):
            with LOCK:
                body = json.dumps(STATUS, ensure_ascii=False, allow_nan=False, indent=2).encode()
            content_type = "application/json; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        global KNOWLEDGE,PROFILES
        path=self.path.split("?")[0]
        if path not in ("/api/knowledge","/api/thermal/profiles"):
            self.send_error(404)
            return
        # Custom per-boot CSRF token; no CORS, no external access or service calls.
        import hmac
        if not hmac.compare_digest(self.headers.get("X-IA-CSRF",""),CSRF):
            self.send_error(403)
            return
        if self.headers.get("Content-Type","").split(";")[0].strip()!="application/json":
            self.send_error(415)
            return
        try:
            size=int(self.headers.get("Content-Length","0"))
            if not 0<size<=(32768 if path=="/api/thermal/profiles" else 8192):
                raise ValueError("Taille invalide")
            self.connection.settimeout(5)
            payload=json.loads(self.rfile.read(size))
            with KNOWLEDGE_LOCK:
                if path=="/api/thermal/profiles":
                    if PROFILES is None:
                        raise OSError("Profil thermique en lecture seule")
                    next_data=thermal.validate_profiles(payload,CATALOG)
                    atomic_json(DATA/"thermal_profiles.json",next_data)
                    PROFILES=next_data
                else:
                    if KNOWLEDGE is None:
                        raise OSError("Mémoire en lecture seule")
                    next_data=validate_knowledge(payload,CATALOG,KNOWLEDGE,
                                dt.datetime.now(dt.timezone.utc).isoformat())
                    atomic_json(DATA/"human_knowledge.json",next_data)
                    KNOWLEDGE=next_data
            status,response=200,{"saved":True}
        except (ValueError,TypeError,UnicodeError) as exc:
            status,response=400,{"error":str(exc)[:200]}
        except Exception:
            status,response=503,{"error":"Mémoire non enregistrée; vérifier le journal"}
        body=json.dumps(response,ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type","application/json; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Length",str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass

def main():
    global KNOWLEDGE,CATALOG,PROFILES
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    options = json.loads(Path("/data/options.json").read_text())
    interval = max(60, min(300, int(options.get("poll_seconds",60))))
    days = max(30,min(365,int(options.get("retention_days",365))))
    max_bytes = max(1,min(8,int(options.get("max_storage_gib",5))))*1024**3
    DATA.mkdir(parents=True, exist_ok=True)
    KNOWLEDGE = load_knowledge(DATA/"human_knowledge.json")
    model_path = DATA/"model.json"
    model = Learner(load_model(model_path))
    PROFILES=thermal.load_profiles(DATA/"thermal_profiles.json")
    shadow_path=DATA/"thermal_shadow.json"
    shadow=thermal.Shadow(thermal.load_shadow(shadow_path))
    solar_path=DATA/"thermal_solar.json"
    solar_model=thermal.Shadow(thermal.load_shadow(solar_path))
    journal = SettingsJournal(DATA/"settings_journal.json")
    try:
        journal.backfill(DATA,time.time())
        journal.checkpoint(time.time())
    except Exception as exc:
        journal.error=type(exc).__name__
        LOG.warning("Journal des réglages: %s",journal.error)
    journal_view=journal.view(time.time())
    last_journal_save=0
    energy=EnergyObserver(DATA/"energy_observer.json")
    try:
        energy.backfill(DATA,time.time())
        energy.checkpoint(time.time())
        energy_view=energy.view(time.time())
    except Exception as exc:
        energy.error=type(exc).__name__
        energy_view={"error":energy.error,"control":False}
        LOG.warning("Observation énergétique: %s",energy.error)
    last_energy_save=0
    experiment={"stage":"initialisation","control":False}
    diagnostics={"status":"initialisation","control":False}
    last_diagnostic=0
    server = ThreadingHTTPServer(("0.0.0.0",8099), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    LOG.info("Observation seule; aucun service HA ni API externe; intervalle=%ss",interval)
    replay_thread=threading.Thread(target=historical_worker,args=(DATA,(PROFILES or {}).get("rooms",{}),time.time()),daemon=True)
    replay_thread.start()
    replay_validators=None
    long_live=None
    last_long_save=0
    last_prune = 0
    last_save = 0
    last_shadow_save = 0
    last_solar_save = 0
    consecutive = 0
    total_cycles = 0
    failures = 0
    while True:
        start = time.monotonic()
        now = time.time()
        try:
            raw = read_states()
            rows = clean(raw,now)
            if not rows:
                raise ValueError("no usable entity records")
            if now-last_prune >= 3600:
                prune(DATA,days,max_bytes,now)
                last_prune=now
            with KNOWLEDGE_LOCK:
                CATALOG=make_catalog(rows)
            size=archive(DATA,{"schema":1,"ts":now,"boot":BOOT,"entities":rows},now)
            try:
                changed=journal.observe(now,rows)
                if changed:
                    model.reset_pending()
                    shadow.reset_pending()
                    solar_model.reset_pending()
                if changed or now-last_journal_save>=300:
                    journal.checkpoint(now)
                    journal_view=journal.view(now)
                    last_journal_save=now
            except Exception as exc:
                journal.error=type(exc).__name__
                journal_view={"error":journal.error,"observational_only":True}
                LOG.warning("Journal des réglages: %s",journal.error)
            try:
                energy.observe(now,rows)
                if now-last_energy_save>=300:
                    energy.checkpoint(now)
                    energy_view=energy.view(now)
                    last_energy_save=now
            except Exception as exc:
                energy.error=type(exc).__name__
                energy_view={"error":energy.error,"control":False}
                LOG.warning("Observation énergétique: %s",energy.error)
            consecutive += 1
            total_cycles += 1
            preds = model.observe(now,rows) if consecutive>=3 else {}
            if now-last_save>=300:
                atomic_json(model_path,{"schema":1,"rooms":model.rooms})
                last_save=now
            # Shadow failure must never interrupt the existing observation and learner.
            shadow_preds={}
            solar_preds={}
            solar_error=None
            shadow_error=None
            with KNOWLEDGE_LOCK:
                profiles=(PROFILES or {}).get("rooms",{})
                profile_ok=PROFILES is not None
            try:
                if consecutive>=3 and profile_ok:
                    base_profiles={k:{a:b for a,b in p.items() if a not in ("solar_surfaces","solar_cover_memory")} for k,p in profiles.items()}
                    shadow_preds=shadow.observe(now,rows,features(rows),base_profiles,preds)
                if now-last_shadow_save>=300:
                    atomic_json(shadow_path,{"schema":1,"rooms":shadow.rooms})
                    last_shadow_save=now
            except Exception as exc:
                shadow.reset_pending()
                shadow_error=type(exc).__name__
                LOG.warning("Modele thermique experimental: %s",shadow_error)
            try:
                solar_profiles={k:p for k,p in profiles.items() if p.get("solar_surfaces")}
                if consecutive>=3 and profile_ok:
                    solar_preds=solar_model.observe(now,rows,features(rows),solar_profiles,shadow_preds)
                if now-last_solar_save>=300:
                    atomic_json(solar_path,{"schema":1,"rooms":solar_model.rooms})
                    last_solar_save=now
            except Exception as exc:
                solar_model.reset_pending()
                solar_error=type(exc).__name__
                LOG.warning("Modele solaire experimental: %s",solar_error)
            try:
                with KNOWLEDGE_LOCK:
                    knowledge=KNOWLEDGE
                experiment=experiment_view(energy,knowledge,now,preds,rows)
            except Exception as exc:
                experiment={"stage":"data_error","error":type(exc).__name__,"control":False}
                LOG.warning("Conseiller experimental: %s",type(exc).__name__)
            if now-last_diagnostic>=300:
                try:
                    diagnostics=diagnostic_view(journal,now,rows,preds,shadow_preds)
                    last_diagnostic=now
                except Exception as exc:
                    diagnostics={"status":"data_error","error":type(exc).__name__,"control":False}
                    LOG.warning("Diagnostic autonome: %s",type(exc).__name__)
            if replay_validators is None and not replay_thread.is_alive():
                replay_validators=load_replay_validators(DATA)
            replay_live={}
            if replay_validators and consecutive>=3 and profile_ok:
                try:
                    for key,validator in replay_validators.items():
                        p=validator.observe(now,rows,features(rows),base_profiles,shadow_preds)
                        replay_live[key]={"rooms":len(p),"paired_evaluations":sum(m["paired_n"] for m in validator.rooms.values()),
                            "predictions":p,"validated":False}
                except Exception as exc:
                    LOG.warning("Evaluation du rejeu: %s",type(exc).__name__)
            long_view={"status":"historical_training","control":False,"horizons_hours":list(LONG_HOURS)}
            try:
                if long_live is None and not replay_thread.is_alive():
                    long_live=load_long_live(DATA)
                if long_live is not None and consecutive>=3 and profile_ok:
                    long_view={"status":"live_evaluation","control":False,"horizons_hours":list(LONG_HOURS),"models":{}}
                    for k,ml in long_live.items():
                        lp=ml.observe(now,rows,profiles)
                        long_view["models"][k]={"predictions":lp,"scores":ml.summary()}
                    if now-last_long_save>=300:
                        atomic_json(DATA/"long_horizon_live.json",{"schema":1,"models":{k:m.rooms for k,m in long_live.items()}})
                        last_long_save=now
            except Exception as exc:
                long_view={"status":"error","error":type(exc).__name__,"control":False}
                LOG.warning("Previsions multi-horizons: %s",type(exc).__name__)
            q={}
            for r in rows.values():
                q[r["q"]]=q.get(r["q"],0)+1
            update_status(phase="observation", last_snapshot=dt.datetime.fromtimestamp(now,dt.timezone.utc).isoformat(),
                          entities=len(rows), quality=q, room_predictions=preds, snapshot_bytes=size,
                          boot=BOOT, consecutive=consecutive, last_error=None,
                          session_samples=total_cycles, session_failures=failures,
                          storage_bytes=sum(p.stat().st_size for p in DATA.glob("obs-*.jsonl.gz")),
                          storage_limit_bytes=max_bytes, retention_days=days, poll_seconds=interval,
                          learned_samples=sum(m["n"] for m in model.rooms.values()),
                          learned_rooms=sum(m["n"]>0 for m in model.rooms.values()),
                          settings_journal=journal_view, energy_observation=energy_view, experiments=experiment, diagnostics=diagnostics,
                          historical_live_validation=replay_live,long_horizon=long_view,
                          diematic_freshness={"status":rows.get(DIEMATIC_PROOF,{}).get("proof_status","missing"),
                              "proof_age_seconds":round(now-rows[DIEMATIC_PROOF]["s"],1) if number(rows.get(DIEMATIC_PROOF,{}).get("s")) is not None else None,
                              "confirmed_count":sum(r.get("freshness_source")=="modbus_confirmed" for r in rows.values()),
                              "entities":{eid:{k:rows[eid].get(k) for k in ("s","q","age","reported_age","freshness_source")} for eid in DIEMATIC_KEYS if eid in rows}},
                          thermal_shadow={"configured_rooms":len(profiles),"profile_ok":profile_ok,
                              "predictions":shadow_preds,"error":shadow_error,"control":False},
                          solar_shadow={"configured_rooms":len(solar_profiles),"context":thermal.solar_context(rows),
                              "predictions":solar_preds,"error":solar_error,"control":False})
            if consecutive<=3 or consecutive%10==0:
                LOG.info("Collecte: %s entites, qualite=%s, modeles=%s, archive=%s octets",
                         len(rows),q,len(preds),size)
        except Exception as exc:
            consecutive=0
            failures += 1
            model.reset_pending()
            model.last=None
            shadow.reset_pending()
            solar_model.reset_pending()
            update_status(phase="degrade", room_predictions={}, consecutive=0,
                          experiments={"stage":"data_error","control":False}, diagnostics={"status":"data_error","control":False},
                          long_horizon={"status":"data_error","control":False},
                          last_error=type(exc).__name__, session_failures=failures)
            LOG.warning("Observation interrompue: %s",type(exc).__name__)
        time.sleep(max(interval-(time.monotonic()-start),10))

if __name__=="__main__":
    main()
