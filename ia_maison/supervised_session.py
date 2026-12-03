"""Offline supervised session protocol. Emits proposals, never actuator calls."""
from dataclasses import dataclass, replace
from datetime import datetime
from math import isfinite

CAP_MINUTES = 20
RESTORE_MARGIN_SECONDS = 60
MAX_OBSERVATION_SECONDS = 30
MAX_TICKET_SECONDS = 15
TERMINAL = frozenset(("cancelled", "restored", "manual_attention"))

def validnum(x):
    return type(x) in (float, int) and isfinite(x)

def iso_epoch(value):
    try:
        dt = datetime.fromisoformat(value)
        return dt.timestamp() if dt.utcoffset() is not None else None
    except (ValueError, TypeError, OverflowError):
        return None

@dataclass(frozen=True)
class Snapshot:
    room: str
    observed_s: float
    target_c: float
    mode: str
    schedule_id: str
    native_transition_s: float
    native_target_c: float
    state_iso: str
    context_id: str
    old_c_stopped_verified: bool
    foreign_override: bool | None
    in_auto_schedule: bool | None
    native_expiry_capability_verified: bool = False
    owned_expiry_s: float | None = None

@dataclass(frozen=True)
class Session:
    session_id: str
    owner: str
    room: str
    phase: str
    original: Snapshot
    start_s: float
    deadline_s: float
    restore_due_s: float
    ticket_expires_s: float
    ticket_id: str
    owned: Snapshot | None = None
    last_reason: str = ""
    accept_manual_fallback: bool = False

@dataclass(frozen=True)
class Ticket:
    session_id: str
    owner: str
    ticket_id: str
    expected: Snapshot
    target_c: float
    expires_s: float
    purpose: str
    native_expiry_s: float | None = None
    accept_manual_fallback: bool = False

@dataclass(frozen=True)
class Result:
    status: str
    reason: str
    ticket: Ticket | None = None

def state_key(s):
    return (s.room, s.target_c, s.mode, s.schedule_id, s.native_transition_s,
            s.native_target_c, s.state_iso, s.context_id, s.old_c_stopped_verified,
            s.foreign_override, s.in_auto_schedule, s.native_expiry_capability_verified, s.owned_expiry_s)

def same_owned_context(previous, current):
    """Allow only monotonic timestamps under the same known command context.
    A new context is not proof of telemetry-only change (even at equal target).
    Keep the final dispatch check exact against the newly journaled snapshot.
    """
    if not isinstance(previous, Snapshot) or not isinstance(current, Snapshot):
        return False
    old, new = iso_epoch(previous.state_iso), iso_epoch(current.state_iso)
    return (old is not None and new is not None and new >= old
            and state_key(replace(current, state_iso=previous.state_iso)) == state_key(previous))

def native_key(s):
    return (s.room, s.mode, s.schedule_id, s.native_transition_s, s.native_target_c)

def usable(s, now):
    if not isinstance(s, Snapshot) or not validnum(now):
        return False
    if not all(validnum(v) for v in (s.observed_s, s.target_c, s.native_transition_s, s.native_target_c)):
        return False
    stamp=iso_epoch(s.state_iso)
    return (0 <= now-s.observed_s <= MAX_OBSERVATION_SECONDS and stamp is not None
            and stamp <= s.observed_s + 2 and bool(s.context_id) and bool(s.room)
            and bool(s.schedule_id) and s.mode=="auto" and s.in_auto_schedule is True
            and s.foreign_override is False and s.old_c_stopped_verified is True
            and s.native_transition_s > now and s.native_target_c == 21.5)

class Supervisor:
    """One explicit owner and one session per CAS journal. Journal has read() and
    compare_and_set(expected,new), which must return True only on durable commit.
    No callbacks, networking, dispatch, timers, or startup write are provided."""
    def __init__(self,journal,owner,allowed_room):
        self.journal=journal
        self.owner=owner
        self.allowed_room=allowed_room
        self._active_session=None
    def _active(self,r):
        return r is not None and r.owner==self.owner and r.session_id==self._active_session
    def _save(self,old,new,ticket=None):
        try:
            if self.journal.compare_and_set(old,new) is True:
                return Result(new.phase,new.last_reason,ticket)
        except Exception:
            pass
        return Result("manual_attention","journal_commit_missing_or_conflicted")
    def begin(self,s,now,session_id,acknowledgment,*,accept_manual_fallback=False):
        if self.journal.read() is not None:
            return Result("held","journal_not_empty_explicit_archive_required")
        if not isinstance(session_id,str) or not session_id or not self.owner:
            return Result("held","invalid_owner_or_session")
        if type(accept_manual_fallback) is not bool:
            return Result("held","invalid_fallback_choice")
        if (not usable(s,now) or s.target_c!=21.5 or s.room!=self.allowed_room
                or (s.native_expiry_capability_verified is not True and not accept_manual_fallback)
                or s.owned_expiry_s is not None):
            return Result("held","native_21_5_or_exclusivity_unverified")
        if acknowledgment!=(self.owner,s.room,s.context_id,s.state_iso,21.5,22.0,session_id,accept_manual_fallback):
            return Result("held","exact_operator_confirmation_missing")
        deadline=min(now+CAP_MINUTES*60,s.native_transition_s)
        due=deadline-RESTORE_MARGIN_SECONDS
        if due-now<MAX_TICKET_SECONDS:
            return Result("held","native_transition_too_close")
        token=session_id+":apply"
        expires=now+MAX_TICKET_SECONDS
        record=Session(session_id,self.owner,s.room,"apply_intent",s,now,deadline,due,expires,token,accept_manual_fallback=accept_manual_fallback)
        native_deadline=None if accept_manual_fallback else deadline
        result=self._save(None,record,Ticket(session_id,self.owner,token,s,22.0,expires,"apply",native_deadline,accept_manual_fallback))
        if result.ticket is not None:self._active_session=session_id
        return result
    def authorize_ticket(self,t,s,now):
        """Revalidate immediately before external dispatch. CAS consumes the
        ticket durably; lost process/send/ACK must be treated as ambiguous."""
        r=self.journal.read()
        if not isinstance(t,Ticket) or not self._active(r) or t.owner!=self.owner:
            return Result("held","foreign_or_missing_ticket")
        restoring=r.phase=="restore_intent"
        if r.phase not in ("apply_intent","restore_intent") or t.session_id!=r.session_id or t.ticket_id!=r.ticket_id:
            return Result("held","ticket_not_pending")
        expected=r.owned if restoring else r.original
        target=r.original.target_c if restoring else 22.0
        if (t.expires_s!=r.ticket_expires_s or t.purpose!=("restore" if restoring else "apply")
            or t.expected!=expected or t.target_c!=target
            or t.accept_manual_fallback is not r.accept_manual_fallback
            or t.native_expiry_s!=(None if restoring or r.accept_manual_fallback else r.deadline_s)):
            return Result("held","ticket_tampered")
        if not usable(s,now) or now<r.start_s or now>=min(t.expires_s,r.deadline_s) or state_key(s)!=state_key(expected):
            phase="manual_attention" if restoring else "cancelled"
            return self._save(r,replace(r,phase=phase,last_reason="stale_or_changed_before_dispatch"))
        phase="restore_sent_unconfirmed" if restoring else "apply_sent_unconfirmed"
        return self._save(r,replace(r,phase=phase),t)
    def readback(self,t,s,now,expected_new_context):
        r=self.journal.read()
        if not self._active(r) or not isinstance(t,Ticket) or t.owner!=self.owner or t.session_id!=r.session_id or t.ticket_id!=r.ticket_id:
            return Result("held","foreign_readback")
        if r.phase not in ("apply_sent_unconfirmed","restore_sent_unconfirmed"):
            return Result("held","no_readback_expected")
        restoring=r.phase=="restore_sent_unconfirmed"
        before=r.owned if restoring else r.original
        desired=r.original.target_c if restoring else 22.0
        before_stamp=iso_epoch(before.state_iso)
        after_stamp=iso_epoch(s.state_iso) if isinstance(s,Snapshot) else None
        if (not usable(s,now) or now<r.start_s or now>=min(r.ticket_expires_s,r.deadline_s)
                or s.target_c!=desired or native_key(s)!=native_key(r.original)
                or (not r.accept_manual_fallback and s.native_expiry_capability_verified is not True)
                or s.owned_expiry_s!=(None if restoring or r.accept_manual_fallback else r.deadline_s)
                or not expected_new_context or s.context_id!=expected_new_context
                or s.context_id==before.context_id or after_stamp is None
                or after_stamp<r.start_s or after_stamp<=before_stamp):
            return self._save(r,replace(r,phase="manual_attention",last_reason="readback_not_proven_no_retry"))
        return self._save(r,replace(r,phase="restored" if restoring else "active",
                                    owned=None if restoring else s,last_reason="readback_confirmed"))
    def restore(self,s,now,acknowledgment):
        r=self.journal.read()
        if not self._active(r) or r.phase!="active":
            return Result("held","no_active_owned_session")
        if not usable(s,now) or now<r.start_s or now>=r.deadline_s or not same_owned_context(r.owned,s):
            return self._save(r,replace(r,phase="manual_attention",last_reason="restore_unsafe_or_foreign_change_no_write"))
        if acknowledgment!=(r.owner,r.room,r.owned.context_id,r.owned.state_iso,22.0,21.5,r.session_id,r.accept_manual_fallback):
            return Result("held","exact_restore_confirmation_missing")
        token=r.session_id+":restore"
        expires=min(now+MAX_TICKET_SECONDS,r.deadline_s)
        pending=replace(r,phase="restore_intent",owned=s,ticket_expires_s=expires,ticket_id=token)
        return self._save(r,pending,Ticket(r.session_id,r.owner,token,s,21.5,expires,"restore",accept_manual_fallback=r.accept_manual_fallback))
    def operator_restore(self,s,now,acknowledgment):
        """New explicit operator instruction, not a claim of prior ownership.
        Only for a previously confirmed boost and before the original deadline.
        No replay of an uncertain restore, no startup dispatch, no extension.
        """
        r=self.journal.read()
        if (not self._active(r) or r.phase!="manual_attention" or r.owned is None
                or r.last_reason!="native_manual_or_evidence_changed_no_write"
                or not r.accept_manual_fallback or not usable(s,now)
                or now<r.start_s or now+MAX_TICKET_SECONDS>r.deadline_s
                or s.room!=r.room or s.target_c!=22.0 or native_key(s)!=native_key(r.original)
                or s.owned_expiry_s is not None):
            return Result("held","operator_restore_not_safe_use_danfoss")
        if acknowledgment!=(r.owner,r.room,s.context_id,s.state_iso,22.0,21.5,r.session_id,True):
            return Result("held","exact_operator_restore_confirmation_missing")
        token=r.session_id+":operator_restore"
        expires=min(now+MAX_TICKET_SECONDS,r.deadline_s)
        pending=replace(r,phase="restore_intent",owned=s,ticket_expires_s=expires,ticket_id=token,
                        last_reason="explicit_operator_restore_not_previous_ownership")
        return self._save(r,pending,Ticket(r.session_id,r.owner,token,s,21.5,expires,"restore",accept_manual_fallback=True))
    def watch(self,s,now):
        r=self.journal.read()
        if r is None:
            return Result("idle","no_session")
        if r.owner!=self.owner:
            return Result("held","foreign_active_session")
        if r.phase in TERMINAL:
            return Result(r.phase,r.last_reason)
        if not self._active(r):
            return Result("manual_attention","restart_prevents_proving_ownership_no_write")
        if not validnum(now):
            return Result("held","invalid_clock")
        if now<r.start_s or now>=r.deadline_s or (r.phase!="active" and now>=r.ticket_expires_s):
            return self._save(r,replace(r,phase="manual_attention",last_reason="session_or_ticket_expired_no_write"))
        if r.phase=="active":
            if not usable(s,now) or not same_owned_context(r.owned,s):
                return self._save(r,replace(r,phase="manual_attention",last_reason="native_manual_or_evidence_changed_no_write"))
            if now>=r.restore_due_s:
                reason="supervised_restore_due_manual_fallback_if_outage" if r.accept_manual_fallback else "operator_restore_confirmation_required"
                return Result("restore_due",reason)
        return Result(r.phase,r.last_reason)
    def recover_after_restart(self):
        r=self.journal.read()
        if r is None:
            return Result("idle","no_session")
        if r.owner!=self.owner:
            return Result("held","foreign_active_session")
        if r.phase in TERMINAL:
            return Result(r.phase,r.last_reason)
        return self._save(r,replace(r,phase="manual_attention",last_reason="restart_prevents_proving_ownership_no_write"))
