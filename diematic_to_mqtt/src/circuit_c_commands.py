"""Serialized, guarded writes for the verified Diematic3 circuit C."""
from circuit_c_trial import BASELINE, TARGET, MAX_SECONDS, IN_FLIGHT, TrialGuard
from circuit_c_stop import StopLatch
from collections import deque
import json
import re
from threading import Lock
import time
from uuid import uuid4

REGISTERS = {"day": 35, "night": 36}
TOPIC_SUFFIX = "/zoneC/verified/set"
PERMANENT_DAY = 4


def valid_word(value):
    return type(value) is int and 190 <= value <= 250 and value % 5 == 0


def identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value) is not None


def permanent_day(mode):
    return type(mode) is int and 0 <= mode < 65535 and (mode & 0x2F) == PERMANENT_DAY


def parse(payload, now):
    if len(payload) > 512:
        return None
    try:
        data = json.loads(payload)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    expires = data.get("expires")
    if (type(expires) not in (int, float) or not now < expires <= now + 120
        or not identifier(data.get("id")) or not identifier(data.get("gate"))):
        return None
    operation = data.get("operation", "step")
    if operation == "stop":
        return data
    if operation == "trial_stop":
        end = data.get("return_by")
        if (not identifier(data.get("trial_id")) or not identifier(data.get("trial_gate"))
                or data["id"] == data["trial_id"] or type(end) not in (int, float)
                or not 0 < end < 1e11):
            return None
        return data
    if operation == "rearm":
        return data if valid_word(data.get("before")) else None
    before, target, owner = data.get("before"), data.get("target"), data.get("owner")
    if operation == "trial":
        end = data.get("return_by")
        if (type(end) not in (int, float) or not now < end <= now + MAX_SECONDS
            or before != BASELINE or target != TARGET or "owner" not in data or owner is not None):
            return None
    if (operation not in ("step", "trial") or data.get("regime") != "day"
        or not valid_word(before) or not valid_word(target) or abs(target-before) != 5
        or (owner is not None and not identifier(owner))):
        return None
    return data


class CircuitCommands:
    def __init__(self, trial_path=None):
        self.trial = TrialGuard(trial_path)
        self.lock = Lock()
        self.pending = None
        self.stop = None
        self.check_read = None
        self.attempted = deque(maxlen=32)
        self.owner = None
        self.baseline = None
        self.gate = uuid4().hex
        self.stop_latch = StopLatch(self.trial.path)
        self.stop_latch.recover_trial_stop(self.trial.detail.get("stop_id"))
        self.stopped = self.stop_latch.blocked
        self.status = {"state": "ready"}
        if self.stopped:
            self.status = {"state": "stopped", "restoration": "unverified",
                           "id": self.stop_latch.record.get("id")}
            if self.stop_latch.record.get("no_owned_write") is True and self.trial.state == "idle":
                self.status["restoration"] = "no_owned_write"

    def enqueue(self, payload, retained, now):
        data = None if retained else parse(payload, now)
        if data is None:
            return
        with self.lock:
            if data["gate"] != self.gate or data["id"] in self.attempted:
                return
            operation = data.get("operation", "step")
            if operation == "trial":
                if self.trial.path is None or self.trial.state != "idle" or self.stop_latch.record.get("cancelled"):
                    return
                monotonic = time.monotonic()
                data["_end_mono"] = monotonic + (data["return_by"] - now)
                data["_expires_mono"] = monotonic + (data["expires"] - now)
            if operation in ("stop", "trial_stop"):
                if self.stopped:
                    return
                cancelled = self.pending
                if operation == "trial_stop":
                    if self.trial.path is None:
                        return
                    reference = {"id": data["trial_id"], "gate": data["trial_gate"],
                                 "return_by": data["return_by"]}
                    if self.trial.state == "idle":
                        # A may have been lost in transit. Do not cancel a queued B,
                        # take its ownership, rotate its gate or write its baseline.
                        if (self.stop_latch.record.get("cancelled") or reference["gate"] != self.gate
                                or (self.pending and self.pending.get("operation") == "trial" and
                                    any(self.pending.get(k) != value for k, value in reference.items()))):
                            return
                        cancelled = {**reference, "operation": "trial"}
                        if (self.owner or self.baseline is not None or self.check_read or
                                (self.pending and self.pending.get("operation") != "trial")):
                            self.stop_latch.stop(data["id"], cancelled, block_channel=False)
                            if self.pending and self.pending.get("operation") == "trial":
                                self.pending = None
                            return
                    elif any(self.trial.detail.get(k) != value for k, value in reference.items()):
                        return
                    elif self.trial.state not in IN_FLIGHT:
                        # Preserve the terminal evidence. An unrelated ordinary
                        # order may already be using this channel.
                        return
                self.stopped = True
                self.stop_latch.stop(data["id"], cancelled, no_owned_write=(
                    self.owner is None and self.baseline is None and not self.check_read and self.trial.state == "idle"))
                self.gate = uuid4().hex
                if self.trial.state in IN_FLIGHT:
                    self.trial.accept_stop(data["id"], self.gate)
                elif self.trial.state == "restored":
                    self.trial.historical("subsequent_stop")
                self.status = {"state": "stopping", "id": data["id"]}
                self.pending = None
                self.stop = data
            elif (self.stop is None and self.check_read is None and self.pending is None
                  and (operation == "rearm" or not self.stopped)):
                self.pending = data

    def forget(self, regime):
        if regime == "day":
            with self.lock:
                self.forget_trial("manual_intervention")
                if self.owner:
                    self.owner = None
                    # Keep the baseline as evidence that restoration is unverified.
                if self.check_read:
                    self.finish_stop("unverified")

    def forget_trial(self, reason):
        # Caller holds the same lock as apply().
        if self.trial.state in IN_FLIGHT:
            self.trial.uncertain(self, reason)
        elif self.trial.state == "restored":
            self.trial.historical("subsequent_manual_command")
        if self.pending and self.pending.get("operation") == "trial":
            self.pending = None

    def manual_mode(self):
        with self.lock:
            self.forget_trial("manual_mode_command")

    def finish_stop(self, restoration, value=None):
        self.status = {**self.status, "state": "stopped", "restoration": restoration, "value": value}
        self.stop = self.check_read = self.owner = self.baseline = None

    def observe_native_read(self, registers):
        # This is the raw synchronous read of the existing Modbus worker, never
        # a cached publication. A partial block may revoke, but cannot confirm.
        with self.lock:
            self.trial.observed(self, registers, permanent_day)

    def observe_complete_scan(self, registers, acquired_at):
        with self.lock:
            if self.trial.last_io_at is not None and acquired_at > self.trial.last_io_at:
                self.trial.observed(self, registers, permanent_day)

    def evidence(self, registers, acquired_at=None):
        with self.lock:
            actual = registers.get(REGISTERS["day"])
            if (acquired_at is not None and self.trial.last_io_at is not None
                    and acquired_at <= self.trial.last_io_at):
                # No C proof from a complete scan that predates the direct bus I/O.
                return None
            if acquired_at is not None:
                self.trial.observed(self, registers, permanent_day)
            if self.trial.state not in IN_FLIGHT and self.owner and self.owner[1] != actual:
                self.owner = None
            if self.check_read:
                actual_ok = actual == self.check_read
                self.finish_stop("confirmed" if actual_ok else "unverified", actual)
            owners = {"day": self.owner[0]} if self.owner else {}
            status = {**self.status, "gate": self.gate}
            if self.trial.path is not None:
                guard = self.trial.detail.copy()
                cancelled = self.stop_latch.record.get("cancelled")
                if cancelled and self.trial.state == "idle":
                    guard = {**cancelled, "state": "cancelled"}
                status.update(trial_guard_version=2, trial_guard=guard,
                              stop_durable=self.stop_latch.durable)
            return owners, status

    def verify(self, registers):
        return self.evidence(registers)[0]

    def apply(self, bus, panel, now):
        # The stop is accepted under the same lock as the write. A Modbus call
        # already in progress may complete before the bridge accepts the stop.
        with self.lock:
            if self.trial.state in IN_FLIGHT or self.trial.state == "unverified":
                request, self.pending = self.pending, None
                if request:
                    self.attempted.append(request["id"])
                return self.trial.service(self, bus, panel, now, request, permanent_day)
            if self.stop:
                return self.apply_stop(bus, panel, now)
            data, self.pending = self.pending, None
            if data is None or now >= data["expires"] or data["id"] in self.attempted:
                return False
            self.attempted.append(data["id"])
            if data.get("operation") == "trial":
                return self.trial.start(self, data, bus, panel, now)
            if data.get("operation") == "rearm":
                circuit = bus.masterReadAnalog(panel, 35, 4, timeout=.4)
                if (isinstance(circuit, dict) and permanent_day(circuit.get(38))
                    and circuit.get(35) == data["before"] and time.time() < data["expires"]
                    and self.owner is None and self.stop_latch.rearm(self.trial.detail.get("stop_id"))):
                    self.baseline = None
                    self.stopped = False
                    self.gate = uuid4().hex
                    self.status = {"state": "ready", "id": data["id"], "value": data["before"]}
                    return True
                return False
            prior = self.owner[0] if self.owner else None
            if self.stopped or prior != data.get("owner"):
                return False
            actual, safe = self.read_guard(bus, panel)
            if actual != data["before"] or not safe or time.time() >= data["expires"]:
                return False
            if self.baseline is None or self.owner is None:
                self.baseline = actual
            self.owner = None
            if bus.masterWriteAnalog(panel, REGISTERS["day"], [data["target"]]):
                self.owner = (data["id"], data["target"])
            return True

    def read_guard(self, bus, panel):
        actual, safe, _ = self.read_guard_details(bus, panel)
        return actual, safe

    def read_guard_details(self, bus, panel):
        circuit = bus.masterReadAnalog(panel, 35, 4, timeout=.4)
        outputs = bus.masterReadAnalog(panel, 427, 2, timeout=.4)
        if not isinstance(outputs, dict):
            return None, False, None
        return self.guard_values(circuit, outputs)

    def read_trial_guard(self, bus, panel):
        # Even an unsuccessful pump read must not discard the separate native
        # mode and register read. Take the latter as close to writing as possible.
        try:
            outputs = bus.masterReadAnalog(panel, 427, 2, timeout=.4)
        except Exception:
            outputs = None
        circuit = bus.masterReadAnalog(panel, 35, 4, timeout=.4)
        return self.guard_values(circuit, outputs)

    @staticmethod
    def guard_values(circuit, outputs):
        if not isinstance(circuit, dict):
            return None, False, None
        day, mode = circuit.get(REGISTERS["day"]), circuit.get(38)
        if not isinstance(outputs, dict):
            return day, False, mode
        pumps, zones = outputs.get(427), outputs.get(428)
        safe = (valid_word(day) and permanent_day(mode)
                and type(pumps) is int and 0 <= pumps < 65535 and not pumps & 0x20
                and type(zones) is int and 0 <= zones < 65535 and bool(zones & 0x20))
        return day, safe, mode

    def apply_stop(self, bus, panel, now):
        if self.baseline is None:
            self.finish_stop("no_owned_write")
            return True
        if not self.owner or now >= self.stop["expires"]:
            self.finish_stop("unverified")
            return True
        actual, safe = self.read_guard(bus, panel)
        if actual is not None and actual != self.owner[1]:
            self.finish_stop("unverified", actual)
            return True
        if not safe:
            return False
        if time.time() >= self.stop["expires"]:
            self.finish_stop("unverified", actual)
            return True
        if actual == self.baseline:
            self.check_read = actual
        elif bus.masterWriteAnalog(panel, REGISTERS["day"], [self.baseline]):
            self.check_read = self.baseline
        else:
            self.finish_stop("unverified")
        self.stop = None
        return True
