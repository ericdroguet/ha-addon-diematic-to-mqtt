"""Fresh FC4 flow acquisition reported by the Wilo bridge, independent of HA delivery."""
from dataclasses import dataclass
from datetime import datetime
import json
import re


FLOW = "sensor.wilo_circuit_c_debit_estime"
FLOW_PROOF = "sensor.wilo_circuit_c_preuve_debit"
MAX_AGE = 120
_SESSION = re.compile(r"[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}")
_UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z")


@dataclass(frozen=True)
class Acquisition:
    value: float
    acquired_at: float
    session: str
    sequence: int


def read_proof(rows, now):
    row = rows.get(FLOW_PROOF, {})
    scalar = rows.get(FLOW, {})
    if not isinstance(row,dict) or not isinstance(scalar,dict):
        return None
    for entity in (row,scalar):
        attrs = entity.get("attributes",{})
        if not isinstance(attrs,dict) or attrs.get("restored"):
            return None
    raw = row.get("state")
    if not isinstance(raw, str) or len(raw)>255:
        return None
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None
        value, acquired, session, sequence = (data[key] for key in ("value","acquired_at","session","sequence"))
        if (type(value) not in (int,float) or not 0 <= value <= 9.5
            or not isinstance(acquired,str) or not _UTC.fullmatch(acquired)
            or not isinstance(session,str) or not _SESSION.fullmatch(session)
            or type(sequence) is not int or sequence <= 0):
            return None
        at = datetime.fromisoformat(acquired[:-1]+"+00:00").timestamp()
        displayed = scalar.get("state")
        if isinstance(displayed, bool) or float(displayed) != value or not 0 <= now-at <= MAX_AGE:
            return None
        return Acquisition(value, at, session, sequence)
    except (ValueError, KeyError, TypeError, OverflowError, OSError):
        return None


class FlowProofTracker:
    def __init__(self, interrupted_at=None):
        self.interrupted_at = interrupted_at
        self.last = None
        self.retired = set()
        self.first = None

    def interrupt(self, now):
        self.interrupted_at = max(now, self.interrupted_at or now)
        self.first = None

    def observe(self, rows, now, *, interrupted=False, evidence=(), timestamps=(), qualify=True):
        sample = read_proof(rows, now)
        last = self.last
        if sample is not None and last is not None:
            if sample.session != last.session:
                if sample.session in self.retired or sample.acquired_at <= last.acquired_at:
                    sample = None
                else:
                    self.retired.add(last.session)
                    # Packets from different bridge processes cannot form a pair.
                    self.interrupt(last.acquired_at)
            elif sample != last and (sample.sequence <= last.sequence or sample.acquired_at <= last.acquired_at):
                sample = None
            elif sample.acquired_at-last.acquired_at > MAX_AGE:
                # The earlier proof expired between polls even if each poll
                # received a currently valid sample.
                self.interrupt(last.acquired_at + MAX_AGE)
        if sample is not None:
            self.last = sample
        if interrupted or sample is None:
            self.interrupt(now)
            return None
        if self.interrupted_at is None:
            return sample
        if not qualify or min((sample.acquired_at,*timestamps)) <= self.interrupted_at:
            return None
        point = (sample.acquired_at, sample.sequence, *timestamps, *evidence)
        if self.first is None or sample.acquired_at-self.first[0] > 150:
            self.first = point
        elif all(current > previous for current,previous in zip(point,self.first)):
            self.interrupted_at = None
            self.first = None
            return sample
        return None
