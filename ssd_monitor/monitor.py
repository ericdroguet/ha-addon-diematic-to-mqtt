"""Local SSD diagnostics only. Never write to a block device or run SMART tests."""
import json, logging, os, re, shutil, subprocess, time, signal
from pathlib import Path
from urllib.request import Request, urlopen
import paho.mqtt.client as mqtt

LOG = logging.getLogger("ssd")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
ROOT = "meylan/ssd"
DEVICE = {"identifiers":["meylan_ssd_monitor"],"name":"Supervision SSD Meylan","manufacturer":"Meylan","model":"SSD monitor","sw_version":"0.1.2"}
METRICS = {
    "disk": ("Disque détecté",None,None),
    "usb_speed": ("Débit USB négocié","Mbit/s",None),
    "free": ("Espace disponible","GB",None),
    "used": ("Occupation disque","%",None),
    "smart_status": ("État SMART",None,None),
    "temperature": ("Température SSD","°C","temperature"),
    "wear": ("Usure SSD","%",None),
    "written": ("Données écrites","GB",None),
    "hours": ("Heures de fonctionnement","h",None),
    "media_errors": ("Erreurs média SMART",None,None),
    "journal_status": ("Accès journaux",None,None),
    "usb_errors": ("Anomalies USB dernière heure",None,None),
    "io_errors": ("Erreurs disque dernière heure",None,None),
    "sqlite_errors": ("Erreurs SQLite dernière heure",None,None),
}
STOP=False
def stop(*_): 
    global STOP
    STOP=True

def read(p):
    try: return p.read_text().strip()
    except OSError: return ""

def find_disk():
    # Only the explicitly identified Crucial X10; never guess sda.
    candidates=[]
    for p in Path("/sys/class/block").glob("sd*"):
        if (p/"partition").exists(): continue
        real=p.resolve()
        model=read(p/"device/model")
        ancestors=[real,*real.parents]
        description=" ".join([model]+[read(a/"product")+" "+read(a/"manufacturer") for a in ancestors])
        if not re.search(r"X10\s*PRO|\bX10\b",description,re.I): continue
        speed=None
        for a in ancestors:
            value=read(a/"speed")
            if value:
                try: speed=float(value); break
                except ValueError: pass
        candidates.append((p.name,model,speed))
    return candidates[0] if len(candidates)==1 else (None,None,None)

def parse_smart(d):
    nv=d.get("nvme_smart_health_information_log",{})
    status=d.get("smart_status",{}).get("passed")
    result={"smart_status":"OK" if status is True else "ALERTE" if status is False else "non disponible",
            "temperature":d.get("temperature",{}).get("current",nv.get("temperature")),
            "hours":d.get("power_on_time",{}).get("hours",nv.get("power_on_hours")),
            "wear":nv.get("percentage_used"),"media_errors":nv.get("media_errors"),
            "written":None}
    n=nv.get("data_units_written")
    if isinstance(n,int): result["written"]=round(n*512000/1e9,3)
    return result

def smart(name):
    unavailable={k:None for k in ("temperature","hours","wear","written","media_errors")}
    if not name: return dict(unavailable,smart_status="disque non identifié")
    # -a queries information only; no -t, -s, -X, or write operations.
    denied=False
    for mode in ([],["-d","sat"]):
        try:
            p=subprocess.run(["smartctl","-a","-j",*mode,"/dev/"+name],capture_output=True,text=True,timeout=12)
            d=json.loads(p.stdout)
            if p.returncode & 3:
                details=" ".join(str(m.get("string","")) for m in d.get("smartctl",{}).get("messages",[]))[:350]
                LOG.info("SMART %s mode=%s code=%s diagnostic=%s",name,mode,p.returncode,details)
                if "permitted" in p.stdout.lower() or "permission denied" in p.stdout.lower():
                    denied=True
                continue
            values=parse_smart(d)
            if any(v is not None for k,v in values.items() if k!="smart_status") or values["smart_status"]!="non disponible":
                return values
        except (OSError,ValueError,subprocess.TimeoutExpired): continue
    return dict(unavailable,smart_status="accès matériel refusé" if denied else "SMART non accessible")

USB=re.compile(r"USB disconnect|reset (?:high|super|full)[- ]speed USB|device descriptor read|uas_eh_abort_handler",re.I)
IO=re.compile(r"I/O error|EXT4-fs error|Buffer I/O error|blk_update_request|journal has aborted",re.I)
SQL=re.compile(r"database disk image is malformed|database corruption|SQLITE_CORRUPT|database or disk is full|disk I/O error",re.I)
def classify(row):
    msg=row.get("MESSAGE","")
    if not isinstance(msg,str): return None
    if row.get("_TRANSPORT")=="kernel":
        if IO.search(msg): return "io_errors"
        if USB.search(msg): return "usb_errors"
    ident=" ".join(str(row.get(k,"")) for k in ("CONTAINER_NAME","SYSLOG_IDENTIFIER","_SYSTEMD_UNIT"))
    if ("homeassistant" in ident.lower() or "recorder" in msg.lower()) and SQL.search(msg): return "sqlite_errors"
    return None

def journal():
    counts={k:0 for k in ("usb_errors","io_errors","sqlite_errors")}
    try:
        # First verify that the read-only journal is actually visible.
        probe=subprocess.run(["journalctl","--merge","-n","1","-o","json","--no-pager","-q"],capture_output=True,text=True,timeout=8)
        if probe.returncode or not probe.stdout.strip(): raise OSError("journal unavailable")
        p=subprocess.run(["journalctl","--merge","--since","1 hour ago","--no-pager","-q","-o","json",
            "--case-sensitive=no","--grep",USB.pattern+"|"+IO.pattern+"|"+SQL.pattern],
            capture_output=True,text=True,timeout=15)
        if p.returncode not in (0,1) or (p.returncode==1 and p.stderr.strip()): raise OSError("journal query failed")
        events=[]
        for line in p.stdout.splitlines():
            row=json.loads(line)
            kind=classify(row)
            if kind:
                counts[kind]+=1
                events.append((kind,row.get("__CURSOR","")))
        return dict(counts,journal_status="OK"),events
    except (OSError,ValueError,subprocess.TimeoutExpired):
        return dict.fromkeys(counts)|{"journal_status":"non accessible"},[]

def api(path,payload=None):
    req=Request("http://supervisor"+path,data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Authorization":"Bearer "+os.environ["SUPERVISOR_TOKEN"],"Content-Type":"application/json"})
    with urlopen(req,timeout=8) as r: return json.load(r)

def alert(key,message):
    try: api("/core/api/services/persistent_notification/create",{"notification_id":"ssd_meylan_"+key,"title":"Supervision SSD Meylan","message":message})
    except Exception as e: LOG.warning("Notification locale indisponible: %s",type(e).__name__)

def discovery(c):
    for key,(name,unit,device_class) in METRICS.items():
        data={"name":name,"unique_id":"meylan_ssd_"+key,"state_topic":ROOT+"/state",
              "value_template":"{{ value_json."+key+" if value_json."+key+" is not none else 'unknown' }}",
              "availability_topic":ROOT+"/availability","device":DEVICE,"expire_after":240}
        if unit: data["unit_of_measurement"]=unit; data["state_class"]="measurement"
        if device_class: data["device_class"]=device_class
        c.publish("homeassistant/sensor/meylan_ssd/"+key+"/config",json.dumps(data),qos=1,retain=True)

def run():
    signal.signal(signal.SIGTERM,stop); signal.signal(signal.SIGINT,stop)
    opts=json.loads(Path("/data/options.json").read_text())
    interval=int(opts.get("smart_minutes",15))*60
    c=mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,client_id="meylan-ssd-monitor")
    c.will_set(ROOT+"/availability","offline",qos=1,retain=True)
    def connected(client,userdata,flags,reason_code,properties):
        if not reason_code.is_failure:
            discovery(client)
    c.on_connect=connected
    while not STOP:
        try:
            svc=api("/services/mqtt")["data"]
            if svc.get("username"): c.username_pw_set(svc["username"],svc.get("password"))
            c.connect(svc["host"],int(svc.get("port",1883)),60)
            break
        except Exception as e:
            LOG.warning("MQTT indisponible: %s",type(e).__name__); time.sleep(15)
    if STOP: return
    c.loop_start()
    values={k:None for k in METRICS}
    last_smart=-1e12; previous_disk=None; seen=None; active=set()
    try:
        while not STOP:
            try:
                disk,model,speed=find_disk()
                usage=shutil.disk_usage("/data")
                values.update(disk=(model or disk or "non identifié"),usb_speed=speed,free=round(usage.free/1e9,2),used=round(100*usage.used/usage.total,2))
                if disk!=previous_disk or time.monotonic()-last_smart>=interval:
                    values.update(smart(disk)); last_smart=time.monotonic(); previous_disk=disk
                j,events=journal(); values.update(j)
                if j["journal_status"]=="OK":
                    current=set(events)
                    if seen is not None:
                        for kind in {x[0] for x in current-seen}: alert(kind,"Nouvelle anomalie détectée dans les journaux : "+kind+". Consulter les journaux HAOS.")
                    seen=current
                faults={}
                if values["smart_status"]=="ALERTE": faults["smart"]="SMART signale une défaillance."
                if values["temperature"] is not None and values["temperature"]>=70: faults["temperature"]="SSD à "+str(values["temperature"])+" °C."
                if values["used"]>=90: faults["space"]="Disque occupé à "+str(values["used"])+" %."
                for key in faults.keys()-active: alert(key,faults[key])
                active=set(faults)
                if c.is_connected():
                    c.publish(ROOT+"/state",json.dumps(values),qos=1,retain=True)
                    c.publish(ROOT+"/availability","online",qos=1,retain=True)
                LOG.info("%s",json.dumps(values,ensure_ascii=False))
            except Exception:
                LOG.exception("Cycle de supervision incomplet")
            for _ in range(60):
                if STOP: break
                time.sleep(1)
    finally:
        if c.is_connected():
            c.publish(ROOT+"/availability","offline",qos=1,retain=True).wait_for_publish(timeout=3)
        c.disconnect(); c.loop_stop()

if __name__=="__main__": run()
