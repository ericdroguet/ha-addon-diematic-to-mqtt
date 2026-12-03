"""Read-only replay of a closed-hour IA Maison observation backup."""
import collections
import datetime as dt
import gzip
import json
from pathlib import Path
import sys
import tarfile
import app
import hydraulic
import inertia
import thermal
from phase_observer import PhaseObserver

def run(path, cutoff_s):
    records=[]
    with tarfile.open(path,"r:gz") as reader:
        for member in reader:
            if not member.isfile() or not member.name.startswith("data/observation/"):
                continue
            if member.name.endswith("/thermal_profiles.json"):
                with reader.extractfile(member) as f:
                    profiles=thermal.validate_profiles(json.load(f))["rooms"]
            if not Path(member.name).name.startswith("obs-") or not member.name.endswith(".jsonl.gz"):
                continue
            with reader.extractfile(member) as f, gzip.open(f,"rt") as lines:
                for line in lines:
                    item=json.loads(line)
                    if item["ts"]<cutoff_s:
                        records.append(item)
    phase=PhaseObserver()
    legacy=inertia.Inertia()
    legacy_strict=inertia.Inertia()
    tracker=hydraulic.Tracker()
    counters=collections.Counter()
    kitchens=collections.Counter()
    prev=None
    for item in sorted(records,key=lambda item:item["ts"]):
        t=item["ts"]
        boot=item.get("boot")
        if prev is not None and t<=prev[0]:
            continue
        if prev is not None and prev[1]!=boot:phase.reset()
        prev=(t,boot)
        strict,_=app.replay_input(item["entities"],t,False)
        inferred,_=app.replay_input(item["entities"],t,True)
        legacy_strict.observe(t,strict,profiles)
        legacy.observe(t,inferred,profiles)
        observation=tracker.observe(t,strict,profiles,boot)
        annotated=phase.step(t,strict,profiles,observation)
        for eid,value in annotated["rooms"].items():
            counters["room_statuses"]+=1
            counters["classifications_with_room_kw"]+=int(value["room_kw"] is not None)
            counters["assessed_circuit_transfer"]+=int(value["circuit_kw_estimated"] is not None)
            counters["training_any"]+=int(any(value["training_eligible"].values()))
            if eid=="climate.cuisine_2":
                kitchens[value["phase"]]+=1
    kitchen="climate.cuisine_2"
    return dict(records=len(records),profiles=len(profiles),labels_global=dict(counters),
                kitchen_labels=dict(kitchens),kitchen_old_strict=legacy_strict.report().get(kitchen),
                kitchen_old_inferred=legacy.report().get(kitchen))

if __name__=="__main__":
    cutoff=dt.datetime.fromisoformat(sys.argv[2]).timestamp()
    print(json.dumps(run(sys.argv[1],cutoff),indent=2))
