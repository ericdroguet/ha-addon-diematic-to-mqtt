"""Read-only local forecast cache, independent of the circuit C regulator."""
from http.client import HTTPException, IncompleteRead
import json
import math
import threading
import time
from urllib.parse import urlencode
from urllib.request import urlopen

ENTITY = "sensor.ia_maison_meteo_prevision"
URL = "https://api.open-meteo.com/v1/forecast"
FIELDS = {
    "shortwave_radiation": ("ghi", "W/m²", 0, 1500),
    "temperature_2m": ("temp", "°C", -40, 55),
    "wind_speed_10m": ("wind", "km/h", 0, 350),
    "cloud_cover": ("cloud", "%", 0, 100),
}
MAX_AGE = 3 * 3600
REFRESH_SECONDS = 30 * 60


def decode(payload):
    """Adapt the legacy solar monitor's UTC/hourly validation to this subset."""
    hourly, units = payload["hourly"], payload["hourly_units"]
    times = hourly["time"]
    if not isinstance(times, list) or not 1 <= len(times) <= 144:
        raise ValueError("Nombre d'heures inattendu")
    series = {field:hourly[field] for field,(_,unit,_,_) in FIELDS.items()
              if units.get(field)==unit and isinstance(hourly.get(field),list) and len(hourly[field])==len(times)}
    rows = {}
    previous = None
    for i, t in enumerate(times):
        if type(t) is not int or t % 3600 or (previous is not None and t <= previous):
            raise ValueError("Horodatage météo invalide")
        previous = t
        values = {}
        for field,(key,_,low,high) in FIELDS.items():
            value = series[field][i] if field in series else None
            values[key] = value if type(value) in (int,float) and low<=value<=high else None
        if any(value is not None for value in values.values()):
            rows[t] = values
    return rows


def fetch(opener=urlopen):
    # Same regional location as the former circuit C solar producer.
    query = urlencode({"latitude":45.21,"longitude":5.78,"timezone":"GMT",
                       "timeformat":"unixtime","wind_speed_unit":"kmh","forecast_days":5,
                       "hourly":",".join(FIELDS)})
    url = URL + "?" + query
    with opener(url,timeout=8) as response:
        if response.geturl()!=url:
            raise OSError("Redirection météo inattendue")
        body = response.read(128 * 1024 + 1)
        remaining = getattr(response,"length",None)
    if len(body)>128 * 1024:
        raise ValueError("Réponse météo trop longue")
    if remaining:
        raise IncompleteRead(body,remaining)
    return json.loads(body)


def solar_total(hourly, start, end):
    """Integrate preceding-hour GHI, as in the legacy solar monitor."""
    if start>=end:
        return None
    total=0.
    for t in range((math.floor(start/3600)+1)*3600,math.ceil(end/3600)*3600+1,3600):
        ghi=hourly.get(t,{}).get("ghi")
        if ghi is None:
            return None
        total+=ghi*(min(t,end)-max(t-3600,start))
    return round(total/3600000,3)


def sample(rows, now, target):
    ent = rows.get(ENTITY,{})
    attrs = ent.get("a",{})
    retrieved = attrs.get("retrieved_at")
    if ent.get("q")!="ok" or type(retrieved) not in (int,float) or not 0<=now-retrieved<=MAX_AGE or target<now:
        return None
    before = math.floor(target/3600)*3600
    after = math.ceil(target/3600)*3600
    hourly = attrs.get("hourly",{})
    left,right = hourly.get(str(before),{}),hourly.get(str(after),{})
    # Temperature, wind and cloud are instantaneous hourly samples. GHI is
    # a preceding-hour mean and retains that resolution at sub-hour leads.
    weight = (target-before)/3600
    values = {"ghi":right.get("ghi")}
    for key in ("temp","wind","cloud"):
        a,b = left.get(key),right.get(key)
        values[key] = a+(b-a)*weight if a is not None and b is not None else None
    if all(value is None for value in values.values()):
        return None
    return {**values,"t":target,"ghi_hour_ending":after,
            "source":"open_meteo","retrieved_at":retrieved}


class ArchiveForecasts:
    """Keep the first complete forecast per issuance in each hourly archive."""
    def __init__(self):
        self.hour = None
        self.written = set()
        self.retrieved = {}

    def encode(self, row, now):
        hour = int(now//3600)
        if hour!=self.hour:
            self.hour=hour
            self.written.clear()
        rows = row["entities"]
        record = rows.get(ENTITY,{})
        attrs = record.get("a",{})
        issued = attrs.get("retrieved_at")
        if "hourly" not in attrs or issued not in self.written:
            return row, issued if "hourly" in attrs else None
        compact = {key:value for key,value in attrs.items() if key!="hourly"}
        return {**row,"entities":{**rows,ENTITY:{**record,"a":compact}}},None

    def restore(self, rows, observed_at):
        record = rows.get(ENTITY,{})
        attrs = record.get("a",{})
        issued = attrs.get("retrieved_at")
        if type(issued) not in (int,float) or not 0<=observed_at-issued<=MAX_AGE:
            return
        if "hourly" in attrs:
            self.retrieved[issued] = attrs["hourly"]
        elif issued in self.retrieved:
            attrs["hourly"] = self.retrieved[issued]


class ForecastCache:
    def __init__(self, path, save, acquire=fetch, clock=time.time):
        self.path = path
        self.save = save
        self.acquire = acquire
        self.clock = clock
        self.lock = threading.Lock()
        self.snapshot = None
        self.error = None
        try:
            stored=json.loads(path.read_text())
            retrieved=stored["retrieved_at"]
            hourly=decode(stored["payload"])
            if stored["schema"]!=1 or type(retrieved) not in (float,int) or not math.isfinite(retrieved) or not hourly:
                raise ValueError("Cache météo invalide")
            self.snapshot = retrieved,hourly
        except FileNotFoundError:
            pass
        except (OSError,ValueError,TypeError,KeyError,AttributeError,OverflowError):
            self.error = "cache_illisible"

    def refresh(self):
        try:
            payload = self.acquire()
            hourly = decode(payload)
            if not hourly:
                raise ValueError("Prévisions absentes")
            retrieved = self.clock()
        except (OSError,HTTPException,ValueError,TypeError,KeyError,AttributeError,OverflowError):
            with self.lock:
                self.error = "acquisition_indisponible"
            return
        error = None
        try:
            saved = {"hourly":{"time":list(hourly),
                               **{field:[row[key] for row in hourly.values()] for field,(key,_,_,_) in FIELDS.items()}},
                     "hourly_units":{field:unit for field,(_,unit,_,_) in FIELDS.items()}}
            self.save(self.path,{"schema":1,"retrieved_at":retrieved,"payload":saved})
        except (OSError,ValueError,TypeError):
            error = "cache_non_persiste"
        with self.lock:
            self.snapshot = retrieved,hourly
            self.error = error

    def run(self, stopping):
        # Refresh only on this worker. Disk I/O and network timeouts never delay a control snapshot.
        while not stopping.is_set():
            with self.lock:
                age = self.clock()-self.snapshot[0] if self.snapshot else None
            if age is not None and 0<=age<REFRESH_SECONDS:
                if stopping.wait(REFRESH_SECONDS-age):
                    return
            self.refresh()
            if stopping.wait(REFRESH_SECONDS):
                return

    def inject(self, rows, now):
        with self.lock:
            snapshot,error = self.snapshot,self.error
        if snapshot is None or not 0<=now-snapshot[0]<=MAX_AGE:
            rows[ENTITY] = {"q":"unavailable","s":None,"age":None,
                            "a":{"source":"open_meteo","error":error or "cache_absent_ou_perime"}}
            return
        retrieved,hourly = snapshot
        forecasts = {str(hours):total for hours in (6,24,72)
                     if (total:=solar_total(hourly,now,now+hours*3600)) is not None}
        rows[ENTITY] = {"q":"ok","s":"open_meteo","age":now-retrieved,
                        "a":{"source":"open_meteo","retrieved_at":retrieved,"error":error,
                             "forecast_kwh_m2":forecasts,
                             "hourly":{str(t):values for t,values in hourly.items()
                                       if retrieved-3600<=t<=retrieved+MAX_AGE+73*3600}}}
