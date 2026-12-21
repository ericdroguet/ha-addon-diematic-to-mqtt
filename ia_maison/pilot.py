"""One real coordinator with restricted actuator and lease contracts."""
import json
import re
from pathlib import Path
from urllib.request import Request
import app
import house_control as h
import thermal

PREVIOUS = "83c464de_ia_maison"

class Transport(h.Backend):
    continuous = False

    def previous_off(self):
        try:
            url = "http://supervisor/addons/" + PREVIOUS + "/info"
            req = Request(url, headers={"Authorization":"Bearer "+self.token, "Cache-Control":"no-store"})
            with self.open(req, timeout=4) as res:
                if res.geturl()!=url or res.getcode()!=200 or res.headers.get("Age") not in (None,"0"):
                    return False
                reply = json.loads(res.read(262144))
            data = reply["data"]
            return (reply["result"]=="ok" and data["slug"]==PREVIOUS
                    and data["state"]=="stopped" and data["boot"]=="manual")
        except Exception:
            return False

    def clear(self):
        return super().clear() and self.previous_off()

    def write(self, eid, target, baseline):
        if eid not in h.DANFOSS or target not in (baseline, baseline+.5) or not self.clear():
            raise ValueError("unverified local dispatch")
        return super().write(eid,target,baseline)

    def write_circuit(self, topic, payload):
        pair = payload["before"],payload["target"]
        op = payload.get("operation","step")
        start = (op=="trial" and pair==(230,225) and payload["owner"] is None
                 and 0 < payload["return_by"]-h.time.time() <= 5400)
        back = op=="step" and pair==(225,230) and bool(payload["owner"])
        if self.continuous:
            owner = payload.get("owner")
            safe = (op=="step" and "owner" in payload and
                    all(type(v) is int and 190<=v<=240 and v%5==0 for v in pair)
                    and abs(pair[0]-pair[1])==5 and h.valid_circuit_gate(payload.get("gate"))
                    and h.valid_circuit_gate(payload.get("id"))
                    and ((pair[0]==230 and owner is None) or h.valid_circuit_gate(owner))
                    and 0 < payload["expires"]-h.time.time() <= 90)
        else:
            safe = start or back
        if payload["regime"]!="day" or not safe or not self.clear():
            raise ValueError("unverified circuit dispatch")
        super().write_circuit(topic,payload)


class Pilot(h.Coordinator):
    single_icon_report = True

    def limit_supervised_trial(self, report, now):
        order = report.get("order") or {}
        permit = self.data.get("supervised_circuit_trial") or {}
        if order.get("eid") in h.DANFOSS:
            if (self.enabled and not self.stop_c and self.salon_icon_mode and self.valeric_danfoss
                    and self.data.get("phase")=="idle" and not self.data.get("order")
                    and permit.get("state","absent") in ("absent","armed","expired","cancelled","restored","restored_history")
                    and order["want"]==order["before"]+.5 and order["end"]<=now+1200):
                return
            report.update(order=None,duty="aucune",reason="correction_locale_suspendue")
            return
        super().limit_supervised_trial(report,now)

    def plan(self, rows, clean, now, *, record=True):
        report = super().plan(rows,clean,now,record=record)
        order = report.get("order") or {}
        if order.get("eid") in h.DANFOSS:
            stamp, proof = h.modbus_proof(rows,now)
            bridge = (proof or {}).get("zone_c_bridge") or {}
            if (stamp is None or stamp>now or proof.get("restored") or proof.get("zone_c_owners")
                    or proof.get("hot_water_pump")!="off" or bridge.get("state")!="ready"
                    or bridge.get("trial_guard_version")!=2
                    or (bridge.get("trial_guard") or {}).get("state") not in ("idle","restored")):
                report.update(order=None,duty="aucune",reason="pont_ou_priorite_non_confirme")
        return report


class ContinuousTransport(Transport):
    continuous = True


class ContinuousPilot(Pilot):
    """Use the verified native adaptive path. Never convert an in-flight trial."""
    @property
    def concurrent_heating(self):
        return not self.supervised_trial_locked and self.salon_icon_mode and self.valeric_danfoss

    def observe_trial_permit(self, now):
        super().observe_trial_permit(now)
        permit = self.data.get("supervised_circuit_trial")
        if (self.enabled and self.circuit_c_supervised_trial is None and self.data.get("phase")=="idle"
                and not self.data.get("order") and not self.data.get("circuit_request")
                and not self.data.get("circuit_c") and isinstance(permit,dict)
                and permit.get("state") in ("cancelled","expired") and not permit.get("id")
                and not permit.get("started_at") and not permit.get("operator_stop")
                and not self.data.get("prior_unused_permit")):
            saved = self.data
            self.data = {k:v for k,v in saved.items() if k!="supervised_circuit_trial"}
            try:
                self.store(prior_unused_permit=permit)
            except Exception:
                self.data = saved
                raise

    def plan(self, rows, clean, now, *, record=True):
        # The adaptive controller may still own a validated step while idle.
        report = h.Coordinator.plan(self,rows,clean,now,record=record)
        order = report.get("order") or {}
        status = report.setdefault("adaptive_circuit",{})
        status.update(continuous=not self.supervised_trial_locked,configured_minimum=19.,configured_maximum=24.)
        if not order:
            return report
        stamp, proof = h.modbus_proof(rows,now)
        bridge = (proof or {}).get("zone_c_bridge") or {}
        saved = self.data.get("circuit_c",{}).get("day",{})
        owners = (proof or {}).get("zone_c_owners")
        ok = (not self.supervised_trial_locked and self.salon_icon_mode and self.valeric_danfoss
              and stamp is not None and stamp<=now and not proof.get("restored")
              and h.plumbing(rows,now,concurrent=self.concurrent_heating)[0] is not None
              and (proof.get("hot_water_pump")=="off" or (
                  not self.wilo_recovery_pending and self.flow_ready is not None
                  and report["hydraulic"]["valid"] and report["hydraulic"]["flow"]>=h.circuit_c.MIN_FLOW))
              and bridge.get("state")=="ready"
              and bridge.get("trial_guard_version")==2 and bridge.get("stop_durable") is True
              and (bridge.get("trial_guard") or {}).get("state")=="idle"
              and owners==({"day":saved["owner"]} if saved.get("owner") else {})
              and bridge.get("gate")==saved.get("gate",bridge.get("gate"))
              and proof.get("zone_c_day")==saved.get("value",23.))
        if order.get("eid") in h.DANFOSS:
            if self.adaptive_policy and (report["hydraulic"].get("fault") or 0) > 0:
                report.update(order=None, duty="aucune", reason="defaut_wilo_signale")
                status["reason"] = report["reason"]
                return report
            ok = ok and order["want"]==order["before"]+.5 and order["end"]<=now+1200
        else:
            ok = (ok and order.get("adaptive_c") and order.get("eid")==h.DAY
                  and order.get("regime")=="day" and 19<=order["want"]<=24
                  and abs(order["want"]-order["before"])==.5)
        if not ok:
            report.update(order=None,duty="aucune",reason="autorite_ou_pont_non_confirme")
            status.update(reason=report["reason"])
        return report


class AdaptivePilot(ContinuousPilot):
    policy_v21 = True


def settings(opts, root):
    enabled = opts.get("enabled") is True
    schedule = opts.get("circuit_c_schedule","")
    if not re.fullmatch(r"schedule\.[a-z0-9_]+",schedule):
        raise ValueError("programme requis")
    root.mkdir(exist_ok=True,parents=True)
    file = root/"thermal_profiles.json"
    if not file.exists() and opts.get("profile_seed"):
        profiles = thermal.validate_profiles(json.loads(opts["profile_seed"]))
        app.atomic_json(file, profiles)
    profiles = thermal.load_profiles(file)
    if enabled and (not profiles or set(profiles["rooms"])!=set(h.DANFOSS)):
        raise ValueError("profils requis")
    continuous = opts.get("adaptive_19_24") is True
    if continuous and opts.get("trial") is True:
        raise ValueError("un seul mode de régulation")
    return dict(poll_seconds=30 if continuous else 60,house_control_enabled=enabled, chambre_valeric_danfoss=True,
                circuit_c_adaptive_enabled=True, circuit_c_minimum=19. if continuous else 22.5,circuit_c_maximum=24. if continuous else 23.,
                circuit_c_supervised_trial="disabled" if continuous else "armed" if enabled and opts.get("trial") is True else "disarmed",
                circuit_c_schedule=schedule,circuit_c_ambient_sources=["salon_tv_icon"],
                inhibited_boost_rooms=opts.get("inhibited_boost_rooms",[]))

if __name__=="__main__":
    opts=json.loads(Path("/data/options.json").read_text())
    continuous=opts.get("adaptive_19_24") is True
    app.main(settings=settings(opts,app.DATA),
             coordinator=AdaptivePilot if continuous else Pilot,
             transport=ContinuousTransport if continuous else Transport)
