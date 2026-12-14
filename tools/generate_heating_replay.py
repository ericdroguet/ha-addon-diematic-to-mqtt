"""Generate the V3 dashboard replay from the pinned add-on and its offline MQTT plant."""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile


CANDIDATE = "f1403bf08447216e29ce5f50bd8abd843f0789c5"
END_MINUTE = 79


def utc(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")


def metric(value, unit, origin, at):
    return {"value": value, "unit": unit, "origin": origin if value is not None else "unknown",
            "confidence": "unknown", "at": at if value is not None else None}


def generate(candidate):
    sys.path.insert(0, str(candidate))
    import app
    import house_control as h
    import inertia
    import test_boost_fixtures as lab
    from test_circuit_ambient_main import CircuitAmbientMainTest

    class JournalReplay(CircuitAmbientMainTest):
        def read_states(self):
            super().read_states()
            # Identical exogenous temperatures to the Salon case of the differential bench.
            for room in (lab.ROOM_A, lab.ROOM_B, lab.ROOM_C, lab.ROOM_D, lab.ROOM_E):
                self.rows[room]["attributes"].update(
                    current_temperature=19.8 if room==lab.ROOM_D else 21.6, hvac_action="idle")
            temp = 21.5 if self.minute<62 else 21.1
            lab.put(self.rows,h.SALON_PROBE,temp,self.now,device_class="temperature",unit_of_measurement="°C")
            # A scenario fact known from t0, independent of demand or later temperatures.
            # A lacks a thermostatic closure on this second, continuously open emitter.
            lab.put(self.rows,"sensor.lab_inventory_open_emitter_a",1,lab.T,
                    room=lab.ROOM_A, circuit="C", emitter="fixed_open", status="verified_inventory")
            if self.reads_this_minute==1:
                # A bridge execution takes place after the observation: freeze its actual inputs.
                self.first_frame=deepcopy(self.rows)
            return list(self.rows.values())

        def publish(self, request, timeout):
            response=super().publish(request,timeout)
            cmd=self.actions[-1]
            self.command_times[cmd["id"]]=utc(self.now)
            return response

        def next_poll(self, event, wait):
            at=utc(self.now)
            root=app.STATUS["house_control"]
            assert root["error"] is None
            report,session=root["decision"],root["session"]
            trace=report.get("circuit_decision_trace") or {}
            water=report.get("adaptive_circuit") or {}
            phase=session["phase"]
            rows=self.first_frame
            proof=rows[h.PROOF]["attributes"]
            probe=rows[h.SALON_PROBE]
            probe_at=utc(h.stamp(probe["last_reported"]))
            room=report["zones"][lab.ROOM_D]
            ambient=float(probe["state"])
            target=room["target"]
            register=proof["zone_c_day"]
            margin=round(ambient-target,3)
            if self.previous is not None:
                stamp,previous_gap,previous_fresh=self.previous
                elapsed=self.now-stamp
                if previous_fresh and 0 < elapsed <= 60:
                    self.degree_hours+=max(0.,previous_gap)*elapsed/3600
                    self.excess_hours+=max(0.,-previous_gap)*elapsed/3600
                    self.observed_seconds+=elapsed
                else:
                    self.unknown_seconds+=elapsed
            self.previous=self.now,-margin,probe_at==at
            counter=float(rows[h.FUEL_TOTAL]["state"])
            if self.initial_counter is None:
                self.initial_counter=counter
            fuel=round(counter-self.initial_counter,4)
            outside=metric(proof.get("ext_temp"),"°C","measured",at)
            forecast=metric(report.get("weather",{}).get("outside_30m"),"°C","estimated",at)
            outside.update(source="diematic",clock="acquired_at")
            prediction=rows[inertia.WX]["attributes"]["hourly"][0]["time"]
            forecast.update(source="synthetic",clock="issued_at",valid_at=prediction)
            forecast_ghi=metric(report.get("weather",{}).get("ghi"),"W/m²","estimated",at)
            forecast_ghi.update(source="synthetic",clock="issued_at",valid_at=prediction)
            measured_ghi=metric(None,"W/m²","unknown",at)
            estimated_fuel={**metric(fuel,"L","estimated",at),"source":"synthetic","clock":"computed_at"}
            measured_fuel=metric(None,"L","unknown",at)
            degree=metric(round(self.degree_hours,5),"°C·h","derived",at)
            excess=metric(round(self.excess_hours,5),"°C·h","derived",at)
            observed=metric(self.observed_seconds,"s","derived",at)
            unknown=metric(self.unknown_seconds,"s","derived",at)
            goal=metric(target,"°C","measured",at)
            supply=metric(proof.get("zone_c_departure_temp"),"°C","measured",at)
            supply_target=metric(proof.get("zone_c_target_temp"),"°C","measured",at)
            position=metric(register,"°C","measured",at)
            for water_metric in (supply,supply_target,position):
                water_metric.update(source="diematic",clock="acquired_at")
            goal.update(source="room_schedule",clock="last_reported",room="D",
                        at=utc(h.stamp(rows[lab.ROOM_D]["last_reported"])))
            for derived in (degree,excess,observed,unknown):
                derived.update(source="room_probe",clock="computed_at")
            room_temp={**metric(ambient,"°C","measured",probe_at),"source":"room_probe","clock":"last_reported","room":"D"}
            if self.minute==6:
                # Audit the first qualification from the actual coordinator, including the separate head.
                self.assertEqual((trace.get("source"),trace.get("source_status"),trace.get("source_age_s")),
                                 (h.SALON_PROBE,"confirmee",0))
                self.assertEqual((trace.get("temperature_c"),trace.get("goal_c")),(ambient,target))
                self.assertEqual((probe["attributes"]["device_class"],probe["attributes"]["unit_of_measurement"],
                                  rows[lab.ROOM_D]["attributes"]["current_temperature"],ambient),
                                 ("temperature","°C",19.8,21.5))
            burner=proof.get("burner_stage1_command")
            flow_samples=[
                ("room_temperature","Pièce D · sonde ambiante",room_temp),
                ("room_target","Pièce D · consigne",goal),
                ("outside_temperature","Extérieur mesuré",outside),
                ("circuit_setting","Circuit C · registre jour",position),
                ("flow_temperature","Circuit C · départ mesuré",supply),
                ("flow_target","Circuit C · cible de départ",supply_target),
                ("burner","Commande brûleur · allure 1",metric({"on":1,"off":0}.get(burner),"0/1","measured",at)),
                ("fuel_estimated_litres","Fioul estimé du banc depuis le début",estimated_fuel),
                ("degree_hours","Pièce D · déficit de confort cumulé",degree),
                ("excess_degree_hours","Pièce D · excès de confort cumulé",excess),
                ("estimated_ghi","Rayonnement global horizontal prévu",forecast_ghi),
                ("measured_ghi","Rayonnement global horizontal mesuré",measured_ghi),
                ("observed_duration","Durée observée pour les degrés-heures",observed),
                ("unknown_duration","Durée sans observation pour les degrés-heures",unknown),
            ]
            # Instruction and confirmations are read from durable transactions, not inferred from temperature.
            journal_path=self.root/"house_control.json"
            journal=json.loads(journal_path.read_text()) if journal_path.exists() else {}
            sent=self.pending
            confirmation=None
            reason=trace.get("reason") or water.get("reason") or report.get("reason")
            action="observe"
            first_veto=None
            if sent is not None:
                action="restore" if phase=="returning" else "propose"
                reason=journal["reason"]
            elif phase=="active":
                cmd=journal.get("circuit_command")
                if self.prior_phase=="pending" and cmd in self.command_times and journal["reason"]=="palier_circuit_confirme_modbus":
                    action,reason="confirmed",journal["reason"]
                    confirmation=self.receipt(cmd,"confirmed")
                else:
                    action,reason="observe",session.get("reason")
            elif phase=="idle" and self.prior_phase=="returning":
                cmd=journal.get("circuit_c",{}).get("day",{}).get("owner")
                if cmd in self.command_times and journal["reason"]=="repli_circuit_confirme":
                    action,reason="restored",journal["reason"]
                    confirmation=self.receipt(cmd,"confirmed")
            elif phase=="idle" and (water.get("reason") or trace.get("reason")):
                action="hold"
                first_veto=water.get("reason") or trace.get("reason")
            resume=None
            alternative=None
            if first_veto=="deux_rapports_ambiants_attendus":
                resume=("Recevoir deux rapports distincts couvrant au moins six minutes dans une fenêtre de quinze minutes, "
                        "avec un écart maximal de 0,6 °C et une tête toujours en régime programmé.")
            elif first_veto=="attente_reference_confort_eau_et_cycles":
                resume=("Constituer 45 minutes de référence continue et trois cycles comparables. "
                        "Sans ces trois cycles, la politique attend au moins trois heures pour réexaminer le cas.")
            elif first_veto=="incident_ou_delai_entre_paliers":
                record=(journal.get("circuit_c") or {}).get("day") or {}
                retry=record.get("retry_after")
                if isinstance(retry,(int,float)) and retry>self.now:
                    resume=("Si le contexte reste comparable, réexaminer le palier après " + utc(retry) +
                            " et vérifier les autres gardes du circuit.")
            elif sent is not None and phase=="returning" and reason=="confort_degrade":
                first_veto="Déficit de confort constaté pendant le palier attribué."
                alternative=(f"Maintenir l’essai à {sent['before']/10:g} °C a été écarté "
                             f"après le déficit ambiant de {-margin:.1f} °C." if margin<0 else None)
                resume="Confirmer au cycle de lecture suivant le registre et le propriétaire de la restitution."
            decision={"room":"D","action":action,"reason":reason,
                      "first_veto":first_veto,"resume_condition":resume,"alternative":alternative,
                      "observed_setting":position,
                      "candidate_setting":metric((sent["target"]/10 if sent else trace.get("candidate_c")),
                                                 "°C","derived",at),
                      "comfort_margin":metric(margin,"°C","derived",probe_at),"confidence":"unknown"}
            rooms=[]
            inventory=rows.get("sensor.lab_inventory_open_emitter_a",{})
            inventory_attrs=inventory.get("attributes",{})
            for letter,eid in zip("ABCDE",(lab.ROOM_A,lab.ROOM_B,lab.ROOM_C,lab.ROOM_D,lab.ROOM_E)):
                data=report["zones"].get(eid)
                if data:
                    head=rows[eid]
                    head_at=utc(h.stamp(head["last_reported"]))
                    head_metric={**metric(head["attributes"]["current_temperature"],"°C","measured",head_at),
                                 "room":letter,"source":"thermostatic_head","clock":"last_reported"}
                    if letter=="D":
                        flow_samples.append(("room_head_temperature","Pièce D · température à la tête",head_metric))
                    else:
                        flow_samples.extend([
                            ("room_temperature","Pièce "+letter+" · température à la tête",head_metric),
                            ("room_target","Pièce "+letter+" · consigne",
                             {**metric(data["target"],"°C","measured",head_at),
                              "room":letter,"source":"room_schedule","clock":"last_reported"}),
                        ])
                    temp=ambient if letter=="D" else data["t"]
                    confirmed=(inventory_attrs.get("room")==eid and inventory_attrs.get("circuit")=="C"
                               and inventory_attrs.get("emitter")=="fixed_open" and inventory.get("state")=="1"
                               and inventory_attrs.get("status")=="verified_inventory"
                               and h.stamp(inventory.get("last_reported"))<=self.now)
                    circulating=proof.get("zone_c_pump")=="on" and float(rows[h.FLOW]["state"])>0
                    source_temperature = room_temp if letter == "D" else head_metric
                    target_metric = {**metric(data["target"], "°C", "measured", head_at),
                                     "source": "room_schedule", "clock": "last_reported"}
                    rooms.append({"temperature": source_temperature, "head_temperature": head_metric,
                                  "ambient_temperature": room_temp if letter == "D" else None, "target": target_metric,
                                  "inventory_verified_at": inventory.get("last_reported") if confirmed else None,
                                  "room":letter,"inventory_passive":"confirmed_present" if confirmed else "unknown",
                                  "passive_emission":"possible" if confirmed and circulating else "unknown","label":"Pièce "+letter,"local_demand":data.get("action"),
                                  "circuit_pump":proof.get("zone_c_pump"),
                                  "comfort_margin":metric(round(temp-data["target"],3),"°C","derived",at),
                                  "confidence":"unknown"})
            point={"at":at,"origin":"derived","samples":[dict(id=key,label=name,**m) for key,name,m in flow_samples],
                   "rooms":rooms,"weather":{"measured_outside":outside,"estimated_outside":forecast,
                                            "measured_ghi":measured_ghi,"estimated_ghi":forecast_ghi},
                   "energy":{"degree_hours":degree,"deficit_degree_hours":degree,"excess_degree_hours":excess,
                             "observed_duration":observed,"unknown_duration":unknown,"measured_litres":measured_fuel,
                             "estimated_litres":estimated_fuel},"decision":decision}
            if confirmation:
                point["confirmation"]=confirmation
            signature=(action,reason,first_veto,phase,register,decision["candidate_setting"]["value"],margin)
            if signature==self.last_signature and not confirmation:
                point.pop("decision")
            self.last_signature=signature
            self.events.append(point)
            self.prior_phase=phase
            n=len(self.applied)
            super().next_poll(event,wait)
            if len(self.applied)>n:
                applied=self.applied[-1]
                actual=self.receipt(applied["id"],"applied")
                self.events.append({"at":at,"origin":"measured",
                    "decision":{**decision,"action":"apply","reason":"registre_relu_au_pont_simule",
                                "observed_setting":metric(self.proof["zone_c_day"],"°C","measured",at),
                                "resume_condition":("Attendre la relecture du registre et du propriétaire "
                                                    "par le coordinateur.")},"confirmation":actual})

        def receipt(self, cmd_id, status):
            n=next(i for i,c in enumerate(self.actions) if c["id"]==cmd_id)
            cmd=self.actions[n]
            return {"status":status,"command_at":self.command_times[cmd_id],
                    "before_c":cmd["before"]/10,"target_c":cmd["target"]/10,
                    "kind":"return" if self.journals[n]["phase"]=="returning" else "step"}

    case=JournalReplay()
    case.setUp()
    try:
        case.command_times={}
        case.events=[]
        case.previous=None
        case.initial_counter=None
        case.degree_hours=case.excess_hours=0.
        case.observed_seconds=case.unknown_seconds=0
        case.prior_phase="idle"
        case.last_signature=None
        case.replay("neutral",configured=True,minutes=END_MINUTE)
        check=[(event["decision"]["action"],event["at"]) for event in case.events if event.get("confirmation")]
        assert check==[("apply",utc(lab.T+51*60)),("confirmed",utc(lab.T+52*60)),
                       ("apply",utc(lab.T+62*60)),("restored",utc(lab.T+63*60))],check
        return {"schema_version":1,"mode":"replay","source_commit":CANDIDATE,
                "scenario":"Sonde d’ambiance et tête en désaccord, suivies d’un déficit de la pièce D",
                "limitations":{"confidence":"La politique ne publie aucun score calibré.",
                    "alternative":"Seul le maintien du palier est documenté lorsque le coordinateur le rejette explicitement pour restituer.",
                    "resume_condition":"Critère de réexamen de la branche active ; les autres gardes restent applicables.",
                    "estimated_litres":"Écart entre index synthétiques de la voie d’estimation par durée de marche ; série prescrite par le banc, sans débitmètre.",
                    "measured_litres":"Aucun instrument de mesure volumétrique dans le rejeu.",
                    "passive_emission":"Un second émetteur de A est déclaré ouvert dans l’inventaire synthétique à t0. Le débit par émetteur et la chaleur délivrée restent inconnus.",
                    "room_temperature":"Sonde ambiante configurée, rapports datés avec classe température et unité °C. La tête ne fournit pas cette courbe.",
                    "degree_hours":"Déficit observé de la pièce D, intégré à gauche en °C·h depuis le premier rapport.",
                    "burner":"Commande de l’allure 1 observée dans la trame simulée.",
                    "measured_ghi":"Aucun pyranomètre ne fournit de rapport dans ce scénario.",
                    "excess_degree_hours":"Excès observé au-dessus de la consigne de la pièce D, intégré sur les mêmes intervalles.",
                    "weather":"La prévision reçue à cet instant porte sur l’horizon +30 minutes."},
                "events":case.events}
    finally:
        case.doCleanups()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo",type=Path,required=True,help="Local repository containing the pinned candidate commit")
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    raw=subprocess.check_output(["git","-C",str(args.repo.resolve()),"archive",CANDIDATE,"ia_maison"])
    with tempfile.TemporaryDirectory() as tmp:
        folder=Path(tmp)
        with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
            for member in tar:
                path=Path(member.name)
                if member.isfile() and path.parent.as_posix()=="ia_maison":
                    (folder/path.name).write_bytes(tar.extractfile(member).read())
        fixture=generate(folder)
    # Keep each event on its own line for reproducible diffs.
    events=fixture.pop("events")
    encode=lambda v:json.dumps(v,ensure_ascii=False,allow_nan=False,separators=(",",":"))
    args.output.write_text(encode(fixture)[:-1]+',"events":[\n'+",\n".join(map(encode,events))+"\n]}\n",
                           encoding="utf-8")
