"""Serialized, guarded writes for the verified Diematic3 circuit C."""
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
    if operation == "rearm":
        return data if valid_word(data.get("before")) else None
    before, target, owner = data.get("before"), data.get("target"), data.get("owner")
    if (operation != "step" or data.get("regime") != "day"
        or not valid_word(before) or not valid_word(target) or abs(target-before) != 5
        or (owner is not None and not identifier(owner))):
        return None
    return data


class CircuitCommands:
    def __init__(self):
        self.lock = Lock()
        self.pending = None
        self.stop = None
        self.check_read = None
        self.attempted = deque(maxlen=32)
        self.owner = None
        self.baseline = None
        self.gate = uuid4().hex
        self.stopped = False
        self.status = {"state": "ready"}

    def enqueue(self, payload, retained, now):
        data = None if retained else parse(payload, now)
        if data is None:
            return
        with self.lock:
            if data["gate"] != self.gate or data["id"] in self.attempted:
                return
            operation = data.get("operation", "step")
            if operation == "stop":
                if self.stopped:
                    return
                self.stopped = True
                self.gate = uuid4().hex
                self.status = {"state": "stopping", "id": data["id"]}
                self.pending = None
                self.stop = data
            elif (self.stop is None and self.check_read is None and self.pending is None
                  and (operation == "rearm" or not self.stopped)):
                self.pending = data

    def forget(self, regime):
        if regime == "day":
            with self.lock:
                if self.owner:
                    self.owner = None
                    # Keep the baseline as evidence that restoration is unverified.
                if self.check_read:
                    self.finish_stop("unverified")

    def finish_stop(self, restoration, value=None):
        self.status = {**self.status, "state": "stopped", "restoration": restoration, "value": value}
        self.stop = self.check_read = self.owner = self.baseline = None

    def evidence(self, registers):
        with self.lock:
            actual = registers.get(REGISTERS["day"])
            if self.owner and self.owner[1] != actual:
                self.owner = None
            if self.check_read:
                actual_ok = actual == self.check_read
                self.finish_stop("confirmed" if actual_ok else "unverified", actual)
            owners = {"day": self.owner[0]} if self.owner else {}
            return owners, {**self.status, "gate": self.gate}

    def verify(self, registers):
        return self.evidence(registers)[0]

    def apply(self, bus, panel, now):
        # The stop is accepted under the same lock as the write. A Modbus call
        # already in progress may complete before the bridge accepts the stop.
        with self.lock:
            if self.stop:
                return self.apply_stop(bus, panel, now)
            data, self.pending = self.pending, None
            if data is None or now >= data["expires"] or data["id"] in self.attempted:
                return False
            self.attempted.append(data["id"])
            if data.get("operation") == "rearm":
                circuit = bus.masterReadAnalog(panel, 35, 4, timeout=.4)
                if (isinstance(circuit, dict) and permanent_day(circuit.get(38))
                    and circuit.get(35) == data["before"] and time.time() < data["expires"]
                    and self.owner is None):
                    self.baseline = None
                    self.stopped = False
                    self.gate = uuid4().hex
                    self.status = {"state": "ready", "id": data["id"], "value": data["before"]}
                    return True
                return False
            prior = self.owner[0] if self.owner else None
            if self.stopped or prior != data["owner"]:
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
        circuit = bus.masterReadAnalog(panel, 35, 4, timeout=.4)
        outputs = bus.masterReadAnalog(panel, 427, 2, timeout=.4)
        if not isinstance(circuit, dict) or not isinstance(outputs, dict):
            return None, False
        pumps, zones = outputs.get(427), outputs.get(428)
        day = circuit.get(REGISTERS["day"])
        safe = (valid_word(day) and permanent_day(circuit.get(38))
                and type(pumps) is int and 0 <= pumps < 65535 and not pumps & 0x20
                and type(zones) is int and 0 <= zones < 65535 and bool(zones & 0x20))
        return day, safe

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
