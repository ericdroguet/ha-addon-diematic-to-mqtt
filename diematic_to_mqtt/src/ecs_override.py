"""A bounded ECS priority override, driven by complete Diematic 3 reads."""

import json
import logging
import math
import os
from pathlib import Path
import re
import tempfile
import time
from uuid import uuid4

ADDRESS = 60
PUMP_WORD = 427
PUMP_BIT = 0x20
COMMAND = "advanced/60/temporary/set"
MAX_SECONDS = 30 * 60
REQUEST_SECONDS = 30
FRESH_SECONDS = 120
IN_FLIGHT = {"queued", "starting", "await_start", "active", "returning", "await_return", "return_retry", "uncertain"}
TERMINAL = {"restored", "relative_observed", "external", "rejected"}
MAX_RETURN_ATTEMPTS = 2
OPERATOR_PHASES = {"active", "return_retry", "uncertain"}
LOG = logging.getLogger(__name__)


def identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value) is not None


def timestamp(value):
    return type(value) in (int, float) and 0 < value < 1e11 and math.isfinite(value)


def pump_on(word):
    return bool(word & PUMP_BIT) if type(word) is int and 0 <= word < 65535 else None


def register(bus, panel, address):
    try:
        reply = bus.masterReadAnalog(panel, address, 1, timeout=.25)
        return reply.get(address) if isinstance(reply, dict) else None
    except Exception:
        return None


class EcsOverride:
    """Called under the same lock as manual priority commands."""

    def __init__(self, path, enabled):
        self.path = Path(path)
        self.enabled = enabled
        self.boot_at = time.time()
        self.latest_at = 0
        self.sample = None
        self.gate = uuid4().hex
        self.record = None
        self.corrupt = False
        self.unverified = None
        try:
            data = json.loads(self.path.read_text())
            if not self.valid_record(data):
                raise ValueError("invalid journal")
            # The first candidate could only enter these phases after a confirmed start.
            return_phase = data["phase"] in {"returning", "await_return"}
            old_return_failure = data["phase"] == "uncertain" and data.get("reason") == "return_not_confirmed"
            data.setdefault("start_confirmed", data["phase"] == "active" or return_phase or old_return_failure)
            data.setdefault("return_attempts", int(return_phase or old_return_failure))
            self.record = data
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            self.corrupt = True
            LOG.error("ECS priority override: journal unavailable; outcome uncertain")
        if self.record:
            self.set_deadline()
            if self.record["phase"] == "queued":
                try:
                    self.save(phase="rejected", reason="restart_before_start")
                except OSError:
                    pass  # Keep the failed journal visible through status().

    @staticmethod
    def valid_record(data):
        if (not isinstance(data, dict) or data.get("schema") != 1 or not identifier(data.get("id"))
                or not isinstance(data.get("phase"), str) or data["phase"] not in IN_FLIGHT | TERMINAL
                or not all(timestamp(data.get(k)) for k in ("issued_at", "deadline", "on_at"))
                or "off_at" not in data
                or type(data.get("start_confirmed", False)) is not bool
                or type(data.get("return_attempts", 0)) is not int or data.get("return_attempts", 0) < 0
                or data.get("manual_until") is not None and not timestamp(data["manual_until"])
                or data.get("last_manual_at") is not None and not timestamp(data["last_manual_at"])
                or data.get("write_at") != 0 and not timestamp(data.get("write_at"))):
            return False
        off = data.get("off_at")
        return (0 < data["deadline"] - data["issued_at"] <= MAX_SECONDS
                and (off is None or timestamp(off) and off > data["on_at"]))

    def save(self, **fields):
        data = {**(self.record or {}), **fields}
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(prefix=".ecs-priority-", dir=self.path.parent)
            with os.fdopen(fd, "w") as stream:
                json.dump(data, stream, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, self.path)
            fd = os.open(self.path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            self.corrupt = True
            LOG.error("ECS priority override: journal write failed; outcome uncertain")
            raise
        finally:
            if tmp is not None:
                Path(tmp).unlink(missing_ok=True)
        previous = self.record
        self.record = data
        if not previous or previous["phase"] != data["phase"]:
            LOG.info("ECS priority override: %s (%s)", data["phase"], data.get("reason"))

    def set_deadline(self):
        self.monotonic_end = time.monotonic() + max(0, self.record["deadline"] - time.time())

    def busy(self):
        return self.corrupt or self.record is not None and self.record["phase"] in IN_FLIGHT

    def fresh(self):
        return self.sample is not None and 0 <= time.time() - self.sample[0] <= FRESH_SECONDS

    def ready(self):
        return (self.enabled and not self.busy() and self.fresh()
                and self.sample[1:] == (1, True, True)
                and (self.record is None or self.record["off_at"] is not None
                     and self.sample[0] > self.record["off_at"]))

    def invalidate(self):
        if self.sample and self.busy():
            LOG.warning("ECS priority override: link unavailable; restoration unconfirmed")
        self.sample = None
        self.gate = uuid4().hex

    def observe(self, registers, at):
        if (not timestamp(at) or at < self.boot_at or at <= self.latest_at
                or not 0 <= time.time() - at <= FRESH_SECONDS):
            return
        self.latest_at = at
        actual = registers.get(ADDRESS)
        if type(actual) is not int or actual not in (0, 1, 2):
            actual = None
        pump = pump_on(registers.get(PUMP_WORD))
        temp = registers.get(62)
        heating = (type(temp) is int and 500 <= temp <= 950
                   and registers.get(59) == registers.get(96) == 550)
        if self.sample is None or self.sample[2] is not pump:
            self.gate = uuid4().hex
        self.sample = (at, actual, pump, heating)
        self.unverified = None
        if self.corrupt:
            return
        if self.record is None:
            if self.enabled and actual == 0:
                self.save(schema=1, phase="uncertain", reason="unowned_zero", id=uuid4().hex,
                          issued_at=at, deadline=at+MAX_SECONDS, on_at=at, off_at=None,
                          write_at=0, start_confirmed=False, return_attempts=0)
            return
        phase = self.record["phase"]
        changes = {}
        if pump is False and self.record["off_at"] is None and at > self.record["on_at"]:
            changes["off_at"] = at
        if actual is not None and at >= self.record.get("write_at", 0):
            if phase == "await_start":
                changes.update(phase="active" if actual == 0 else "rejected", reason="start_readback",
                               start_confirmed=actual == 0)
            elif phase in ("starting", "uncertain", "return_retry") and actual != 0:
                changes.update(phase="external", reason="priority_changed_or_never_applied")
            elif phase == "starting":
                changes.update(phase="uncertain", reason="start_attribution_missing")
            elif phase == "active" and actual != 0:
                changes.update(phase="external", reason="manual_priority_observed")
            elif phase in ("returning", "await_return"):
                if actual == 1:
                    result = "restored" if phase == "await_return" else "relative_observed"
                    changes.update(phase=result, reason="relative_priority_readback")
                elif actual == 2:
                    changes.update(phase="external", reason="manual_priority_observed")
                elif (phase == "returning" and self.record["start_confirmed"]
                      and self.record["return_attempts"] < MAX_RETURN_ATTEMPTS):
                    changes.update(phase="return_retry", reason="resume_confirmed_return")
                else:
                    changes.update(phase="uncertain", reason="return_not_confirmed")
            elif self.enabled and phase in TERMINAL and actual == 0:
                changes.update(phase="uncertain", reason="unowned_zero", start_confirmed=False,
                               on_at=at, off_at=None, manual_until=None)
        if changes:
            self.save(**changes)

    def enqueue(self, payload, retained):
        if retained or not isinstance(payload, bytes) or len(payload) > 512 or not self.ready():
            return False
        try:
            data = json.loads(payload)
        except (ValueError, TypeError):
            return False
        if not isinstance(data, dict):
            return False
        now = time.time()
        cmd_id, issued, deadline = (data.get(key) for key in ("id", "issued_at", "deadline"))
        if (not identifier(cmd_id) or self.record and cmd_id == self.record["id"]
                or data.get("gate") != self.gate or not timestamp(issued) or not timestamp(deadline)
                or not 0 <= now - issued < REQUEST_SECONDS
                or not now < deadline <= issued + MAX_SECONDS):
            return False
        self.save(schema=1, phase="queued", reason="request_recorded", id=cmd_id, issued_at=issued,
                  deadline=deadline, on_at=self.sample[0], off_at=None, gate=self.gate, write_at=0,
                  start_confirmed=False, return_attempts=0, manual_until=None, last_manual_at=None,
                  return_source=None)
        self.set_deadline()
        return True

    def expired(self):
        return (not self.record["issued_at"] <= time.time() < self.record["deadline"]
                or time.monotonic() >= self.monotonic_end)

    def start_expired(self):
        return self.expired() or time.time() - self.record["issued_at"] >= REQUEST_SECONDS

    def manual_due(self):
        until = self.record.get("manual_until")
        return (self.record["phase"] in OPERATOR_PHASES and until is not None
                and 0 < until-time.time() <= REQUEST_SECONDS)

    def manual_ready(self):
        if (self.corrupt or self.record is None or self.record["phase"] not in OPERATOR_PHASES
                or self.manual_due() or not self.fresh() or self.sample[1] != 0):
            return False
        last = self.record.get("last_manual_at")
        return last is None or time.time()-last >= REQUEST_SECONDS

    def enqueue_manual_return(self):
        if not self.manual_ready():
            return False
        now = time.time()
        self.save(manual_until=now+REQUEST_SECONDS, last_manual_at=now)
        return True

    def return_due(self):
        return (not self.corrupt and self.record is not None and (
            self.manual_due() or self.record["phase"] == "return_retry"
            or self.record["phase"] == "active" and (self.expired() or self.record["off_at"] is not None)))

    def apply(self, bus, panel, master_started):
        if self.corrupt or self.record is None:
            return False
        phase = self.record["phase"]
        if phase == "queued":
            if (self.start_expired()
                    or self.record["off_at"] is not None or self.record["gate"] != self.gate):
                self.save(phase="rejected", reason="start_expired_or_charge_ended")
                return True
            if not self.fresh() or self.sample[1:] != (1, True, True):
                return False
        elif not self.return_due():
            return False
        if time.time() - master_started > .6 or not self.fresh():
            return False

        starting = phase == "queued"
        if starting and pump_on(register(bus, panel, PUMP_WORD)) is not True:
            self.save(phase="rejected", reason="pump_preflight_not_on")
            return True
        actual = register(bus, panel, ADDRESS)
        expected = 1 if starting else 0
        if type(actual) is not int or actual not in (0, 1, 2):
            self.unverified = "priority_preflight_unavailable"
            return True
        if actual != expected:
            self.save(phase="external", reason="manual_priority_at_preflight")
            return True
        if time.time() - master_started > 1.0 or starting and self.start_expired():
            return True

        previous = self.record
        manual_until = None
        changes = {}
        if starting:
            reason = "start"
        else:
            if not self.return_due():
                return True  # The explicit command expired during preflight.
            manual = self.manual_due()
            manual_until = previous.get("manual_until") if manual else None
            reason = ("manual_return" if manual else "resume_confirmed_return" if phase == "return_retry"
                      else "deadline" if self.expired() else "pump_finished")
            source = "manual" if manual else "recovery" if phase == "return_retry" else "automatic"
            changes.update(return_attempts=previous["return_attempts"]+1, manual_until=None, return_source=source)
        self.save(phase="starting" if starting else "returning", reason=reason, write_at=time.time(), **changes)
        if (time.time() - master_started > 1.0 or starting and self.start_expired()
                or manual_until is not None and not 0 < manual_until-time.time() <= REQUEST_SECONDS):
            if starting:
                self.save(phase="rejected", reason="master_window_expired")
            else:
                self.save(**{**previous, "manual_until": manual_until,
                             "return_source": previous.get("return_source")})
            return True
        try:
            acknowledged = bool(bus.masterWriteAnalog(panel, ADDRESS, [0 if starting else 1]))
        except Exception:
            acknowledged = False
        if acknowledged:
            self.save(phase="await_start" if starting else "await_return")
        else:
            LOG.warning("ECS priority override: write outcome uncertain; awaiting readback")
        return True

    def status(self):
        if not (self.enabled or self.record or self.corrupt):
            return None
        record = self.record or {}
        phase = record.get("phase", "idle")
        reason = record.get("reason")
        alert = ("journal" if self.corrupt else reason if phase == "uncertain" else None)
        if self.corrupt or self.unverified or phase in {"starting", "returning"}:
            phase, reason = "uncertain", self.unverified or ("journal" if self.corrupt else reason)
        elif self.busy() and (not self.fresh() or self.sample[1] is None):
            phase, reason = "uncertain", "no_fresh_modbus_read"
        if alert is None and phase == "uncertain" and self.record:
            alert = reason
        return {"state": phase, "reason": reason, "id": record.get("id"), "ready": self.ready(),
                "value": self.sample[1] if self.fresh() else None, "gate": self.gate,
                "return_source": record.get("return_source"), "alert": alert}
