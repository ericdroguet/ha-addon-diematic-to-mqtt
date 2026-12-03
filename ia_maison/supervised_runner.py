"""Integration of scoped transport and the supervised session. No startup writes."""
from dataclasses import asdict, replace
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import tempfile
import threading
import time
from uuid import uuid4

from supervised_schedule import read_schedule
from supervised_session import Session, Snapshot, Supervisor, TERMINAL
from supervised_transport import ROOM, SupervisedTransport
LOG=logging.getLogger(__name__)
OWNER="ia-maison-supervised-ingress"
START, END=21.5, 22.0

class FileJournal:
    """Atomic replacement. A corrupted journal blocks commands instead of erasing evidence."""
    def __init__(self,path):
        self.path=Path(path)
        self.lock=threading.RLock()

    def _read_document(self):
        try:
            if self.path.stat().st_size>131072:
                raise ValueError("pilot journal too large")
            raw=json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"schema":1,"current":None,"history":[]}
        if not isinstance(raw,dict) or set(raw)!={"schema","current","history"} or raw["schema"]!=1 or not isinstance(raw["history"],list):
            raise ValueError("invalid pilot journal")
        return raw

    @staticmethod
    def _session(s):
        if s is None:return None
        a=dict(s)
        a["original"]=Snapshot(**a["original"])
        if a["owned"] is not None:a["owned"]=Snapshot(**a["owned"])
        return Session(**a)

    def read(self):
        with self.lock:
            return self._session(self._read_document()["current"])

    def compare_and_set(self,expected,new):
        with self.lock:
            d=self._read_document()
            if self._session(d["current"])!=expected:
                return False
            if new is None and expected is not None:
                d["history"]=(d["history"]+[{"session_id":expected.session_id,"phase":expected.phase,"time":time.time()}])[-50:]
            d["current"]=asdict(new) if new is not None else None
            tmp=None
            try:
                with tempfile.NamedTemporaryFile(mode="w",dir=self.path.parent,prefix=".ia-pilot-",encoding="utf-8",delete=False) as f:
                    tmp=f.name
                    json.dump(d,f,allow_nan=False)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp,self.path)
                tmp=None
                fd=os.open(self.path.parent,os.O_RDONLY)
                try:os.fsync(fd)
                finally:os.close(fd)
                return True
            finally:
                if tmp is not None:Path(tmp).unlink(missing_ok=True)

class PilotRunner:
    def __init__(self,path,token,*,enabled=False,transport=None,clock=time.time,sleep=time.sleep):
        self.enabled=enabled is True
        self.clock=clock
        self.sleep=sleep
        self._until=None
        self._lock=threading.RLock()
        self.journal=FileJournal(path)
        self.core=Supervisor(self.journal,OWNER,ROOM)
        self.transport=transport if transport is not None else SupervisedTransport(token,guard=self._allowed,clock=clock)
        self.blocked=None
        try:self.core.recover_after_restart()
        except (OSError,ValueError,TypeError,KeyError):
            self.blocked="journal_illisible_verifier_danfoss"
        self.last_reason=self.blocked

    def _allowed(self):
        return self.enabled and not self.blocked and self._until is not None and self.clock()<self._until

    def _data(self,raw=None):
        raw=raw or self.transport.read_room(ROOM)
        if raw is None:
            return None,None
        modes=self.transport.read_danfoss_modes()
        stopped=self.transport.old_regulator_stopped()
        now=self.clock()
        native=read_schedule(dict(raw.schedule),raw.at_home_setpoint,raw.away_setpoint,now)
        if not native or not modes or not modes.permits_pilot or raw.mode!="auto" or raw.room_state!="Normal" or not raw.context_id:
            return None,raw
        if not (0<=now-raw.observed_at<=25 and 0<=now-modes.observed_at<=25):
            return None,raw
        identity,end,target=native
        row=Snapshot(ROOM,now,raw.target_c,raw.mode,identity,end,target,
                     datetime.fromtimestamp(raw.updated_at,timezone.utc).isoformat(),
                     raw.context_id,stopped,False,True)
        return row,raw

    def _attention(self,reason):
        self.last_reason=reason
        LOG.warning("Pilotage supervisé Salon TV : %s ; vérifier la consigne dans Danfoss",reason)
        try:
            r=self.journal.read()
            if r is not None and r.phase not in TERMINAL:
                if not self.journal.compare_and_set(r,replace(r,phase="manual_attention",last_reason=reason)):
                    self.blocked="journal_non_verifie"
        except Exception:
            self.blocked="journal_non_verifie"
        return {"status":"manual_attention","reason":reason}

    def _dispatch(self,intent):
        ticket=intent.ticket
        if ticket is None:
            return {"status":intent.status,"reason":intent.reason}
        state,raw=self._data()
        grant=self.core.authorize_ticket(ticket,state,self.clock())
        if grant.ticket is None:
            return {"status":grant.status,"reason":grant.reason}
        self._until=ticket.expires_s
        try:
            receipt=self.transport.set_temperature(ROOM,ticket.target_c,raw)
        except Exception:
            return self._attention("envoi_inconnu_ne_pas_repeter")
        finally:
            self._until=None
        if receipt.status!="dispatch_accepted" or not receipt.context_id:
            return self._attention("envoi_danfoss_non_attribuable_ne_pas_repeter")
        for _ in range(8):
            if self.clock()>=ticket.expires_s:break
            proof=self.transport.verify_target(ROOM,ticket.target_c,receipt.snapshot,receipt.issued_at,receipt.context_id)
            if proof.status=="ha_observed":
                reading,_=self._data(proof.snapshot)
                verdict=self.core.readback(ticket,reading,self.clock(),receipt.context_id)
                self.last_reason=verdict.reason
                return {"status":verdict.status,"reason":verdict.reason}
            if proof.status!="verification_pending":break
            self.sleep(.45)
        return self._attention("retour_danfoss_non_verifie_ne_pas_repeter")

    def _restore(self,s,r):
        owned=r.owned
        ack=(OWNER,ROOM,owned.context_id,owned.state_iso,END,START,r.session_id,r.accept_manual_fallback)
        return self._dispatch(self.core.restore(s,self.clock(),ack))

    def action(self,key,*,accept_manual_fallback=False,session_id=None):
        with self._lock:
            if not self.enabled or self.blocked:
                return {"status":"disabled_or_blocked"}
            r=self.journal.read()
            # Bind every session-scoped operator action to the displayed session.
            # Check under the same lock as session creation/closure and dispatch.
            if key in ("restore", "confirm_restore", "ack") and (
                r is None or not isinstance(session_id,str) or session_id!=r.session_id
            ):
                return {"status":"stale_session","reason":"actualiser_la_session_avant_toute_commande"}
            if key=="start":
                if r is not None or accept_manual_fallback is not True:
                    return {"status":"held","reason":"confirmer_ou_clore_la_session_ceci_n_est_pas_un_ordre"}
                state,raw=self._data()
                if state is None or raw.current_c>=START:
                    self.last_reason="pas_de_deficit_ou_mode_non_verifie"
                    return {"status":"held","reason":self.last_reason}
                uid=uuid4().hex
                ack=(OWNER,ROOM,state.context_id,state.state_iso,START,END,uid,True)
                result=self._dispatch(self.core.begin(state,self.clock(),uid,ack,accept_manual_fallback=True))
                self.last_reason=result.get("reason")
                return result
            if key=="restore" and r is not None and r.phase=="active":
                s,_=self._data()
                return self._restore(s,r)
            if key=="confirm_restore" and r is not None and r.phase=="manual_attention":
                if accept_manual_fallback is not True:
                    return {"status":"held","reason":"confirmation_explicite_requise"}
                state,_=self._data()
                if state is None:
                    return {"status":"held","reason":"etat_non_verifie_utiliser_danfoss"}
                ack=(OWNER,ROOM,state.context_id,state.state_iso,END,START,r.session_id,True)
                return self._dispatch(self.core.operator_restore(state,self.clock(),ack))
            if key=="ack" and r is not None and r.phase in TERMINAL:
                s,_=self._data()
                if s and s.target_c==START and self.journal.compare_and_set(r,None):
                    self.last_reason=None
                    return {"status":"verified_and_closed"}
                return {"status":"check_physical_target_before_closing"}
            return {"status":"no_matching_session"}

    def tick(self):
        """One automatic return attempt in this same operator-authorized session, never after restart."""
        if not self.enabled or self.blocked or not self._lock.acquire(blocking=False):
            return
        try:
            r=self.journal.read()
            if r is None or r.phase!="active":return
            s,raw=self._data()
            verdict=self.core.watch(s,self.clock())
            if verdict.status=="manual_attention":
                self._attention(verdict.reason)
            elif verdict.status=="restore_due" or (verdict.status=="active" and raw and raw.current_c>=START):
                self._restore(s,r)
        except Exception:
            self._attention("surveillance_interrompue_reprise_manuelle")
        finally:
            self._lock.release()

    def view(self):
        try:r=self.journal.read() if not self.blocked else None
        except (ValueError,TypeError,KeyError,OSError):return {"status":"manual_attention","enabled":False}
        status=self.blocked or (r.phase if r else "idle" if self.enabled else "disabled")
        return {"status":status,"enabled":self.enabled and not self.blocked,
                "reason":r.last_reason or self.last_reason if r else self.last_reason,
                "deadline_s":r.deadline_s if r else None,
                "session_id":r.session_id if r else None,
                "can_start":self.enabled and not self.blocked and r is None,
                "can_restore":self.enabled and not self.blocked and r is not None and r.phase=="active",
                "can_confirm_restore":self.enabled and not self.blocked and r is not None
                    and r.phase=="manual_attention" and r.owned is not None
                    and r.last_reason=="native_manual_or_evidence_changed_no_write"
                    and self.core._active(r) and self.clock()+15<=r.deadline_s,
                "can_ack":self.enabled and not self.blocked and r is not None and r.phase in TERMINAL}
