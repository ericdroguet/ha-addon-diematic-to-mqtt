"""Offline-only proposals; no HA clients, credentials, I/O, or real backend."""
from dataclasses import dataclass
from math import isfinite

def numeric(x):
    return type(x) in (float,int) and isfinite(x)

@dataclass(frozen=True)
class Decision:
    lever: str
    reason: str
    room: str | None = None
    target: float | None = None
    restore_target: float | None = None
    deadline_s: float | None = None

def choose(s):
    """s is a validated point-in-time analysis with explicit tri-state evidence."""
    def hold(reason):
        lease=s.get("episode")
        now=s.get("now_s")
        if isinstance(lease,dict) and isinstance(lease.get("room"),str) and lease["room"] and numeric(now) and numeric(lease.get("deadline_s")) and now>=lease["deadline_s"]:
            return Decision("hold","manual_attention_restore_unverified:"+reason,lease["room"],deadline_s=lease["deadline_s"])
        return Decision("hold",reason)
    if not all(s.get(k) is True for k in ("input_fresh","demand_complete","departure_confirmed","circuit_safe","owner_clear","native_stable","confounders_clear")):
        return hold("gates_unknown_or_failed")
    if s.get("manual_intervention") is not False or s.get("ecs_active") is not False or s.get("control_paused") is not False:
        return hold("manual_ecs_or_paused")
    if s.get("circuit_c_writer_stopped_verified") is not True:
        return hold("old_c_writer_not_verified_stopped")
    now=s.get("now_s")
    departure=s.get("departure_c")
    limit=s.get("approved_departure_ceiling_c")
    if not all(numeric(v) for v in (now,departure,limit)) or not 0 < departure < limit:
        return hold("departure_limit_or_not_verified")
    demands=s.get("deficit_rooms")
    if not isinstance(demands,list) or not all(isinstance(r,str) and r for r in demands) or len(set(demands)) != len(demands):
        return hold("invalid_demand_topology")
    episode=s.get("episode")
    if episode is not None:
        if not isinstance(episode,dict) or s.get("episode_ownership_verified") is not True:
            return hold("episode_ownership_unknown")
        if not episode.get("room") or episode.get("room")!=s.get("locally_eligible_room") or s.get("native_or_manual_override") is not False:
            return hold("episode_room_or_native_override")
        refs=(episode.get("restore_target"),episode.get("deadline_s"),episode.get("started_s"),s.get("local_target_c"),s.get("room_c"),s.get("comfort_objective_c"))
        if not all(numeric(v) for v in refs):return hold("episode_data_invalid")
        prior, deadline, started, current, t, comfort=refs
        if not started<=now or deadline!=started+3600 or episode.get("verified_target")!=current or not 16<=comfort<=24:
            return hold("episode_readback_mismatch")
        if t>=comfort or now>=deadline:
            return Decision("local_danfoss","restore_intent_only",episode.get("room"),prior,prior,deadline)
        if demands!=[episode.get("room")]:return hold("observe_previous_stage")
    if not demands:
        return hold("no_deficit")
    hydraulic=s.get("hydraulics")
    if hydraulic=="reliable_distribution_fault":
        return Decision("investigate_wilo_distribution","reliable_circuit_or_distribution_fault")
    if len(demands)>=2:
        if hydraulic=="reliable_flow_supply_insufficient" and s.get("broad_deficit_proven") is True and s.get("local_delivery_verified") is True and s.get("central_headroom_verified") is True:
            return Decision("central_circuit_c","distributed_unmet_demand_proposal_only")
        return hold("central_cause_not_verified")
    if hydraulic!="reliable_warm_circulation":
        return hold("hydraulics_unknown")
    room=demands[0]
    t=s.get("room_c")
    comfort=s.get("comfort_objective_c")
    current=s.get("local_target_c")
    cap=s.get("approved_local_ceiling_c")
    if s.get("locally_eligible_room")!=room or s.get("native_or_manual_override") is not False:
        return hold("local_ownership_not_verified")
    if not all(numeric(v) for v in (t,comfort,current,cap)) or not 16<=comfort<=24:
        return hold("local_temperature_or_ceiling_unknown")
    if episode is not None:
        if s.get("progress_still_inadequate") is not True or s.get("minimum_stage_dwell_elapsed") is not True:
            return hold("observe_previous_stage")
    else:
        if t>=comfort or s.get("deficit_sustained") is not True or current!=comfort or not 21<=comfort<22:
            return hold("no_verified_local_trial")
        prior=current; deadline=now+3600
    step=22 if episode is None else {22:23,23:24}.get(current)
    if step is None or step>cap or now>=deadline:
        return hold("ceiling_or_deadline")
    return Decision("local_danfoss","hypothetical_step",room,step,prior,deadline)

class FakeBackend:
    """In-memory scriptable double: not a live adapter interface."""
    def __init__(self,state,fail_readback=False):
        self.state=state.copy()
        self.writes=[]
        self.fail_readback=fail_readback
    def snapshot(self):
        return {**self.state,"target":None} if self.fail_readback and self.writes else self.state.copy()
    def compare_and_set(self, expected, target):
        if self.state!=expected:return False
        self.writes.append(target)
        self.state["target"]=target
        self.state["revision"]+=1
        return True

def rehearsal(backend, decision, confirmation, expected, now):
    """Only exact fake type; never retry failed CAS/readback or dispatch automatically."""
    if type(backend) is not FakeBackend or decision.lever!="local_danfoss" or decision.reason not in ("hypothetical_step","restore_intent_only"):
        return "held"
    keys=("revision","target","owner","native_mode","restore_verifiable","circuit_c_writer_stopped_verified")
    if not isinstance(expected,dict) or not all(k in expected for k in keys):
        return "held"
    if expected["owner"]!="test_operator" or expected["restore_verifiable"] is not True or expected["circuit_c_writer_stopped_verified"] is not True:
        return "held"
    if not numeric(now) or not numeric(decision.deadline_s):
        return "held"
    if decision.reason=="hypothetical_step" and now>=decision.deadline_s:
        return "held"
    if decision.reason=="restore_intent_only" and (decision.target!=decision.restore_target or expected.get("verified_lease_deadline")!=decision.deadline_s):
        return "held"
    if type(expected["revision"]) is not int or expected.get("room")!=decision.room:
        return "held"
    if confirmation != (decision.room,decision.target,expected["revision"],expected["native_mode"],expected["target"],decision.deadline_s):
        return "held"
    if backend.snapshot()!=expected:
        return "held"
    if not backend.compare_and_set(expected,decision.target):
        return "held"
    wanted={**expected,"target":decision.target,"revision":expected["revision"]+1}
    return "rehearsed_verified" if backend.snapshot()==wanted else "ambiguous_stop"
