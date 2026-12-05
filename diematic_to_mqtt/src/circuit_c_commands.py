"""One guarded MQTT command at a time, confirmed by a complete Diematic read."""
from collections import deque
import json
from queue import Empty, Full, Queue
import re
import time

REGISTERS = {"day": 35, "night": 36}
TOPIC_SUFFIX = "/zoneC/verified/set"


def valid_word(value):
    return type(value) is int and 190 <= value <= 250 and value % 5 == 0


def parse(payload, now):
    if len(payload) > 512:
        return None
    try:
        data = json.loads(payload)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    when = data.get("expires")
    regime = data.get("regime")
    before, target = data.get("before"), data.get("target")
    owner, identifier = data.get("owner"), data.get("id")
    if (type(when) not in (int, float) or not now < when <= now + 120
        or regime not in ("day", "night") or not valid_word(before) or not valid_word(target)
        or abs(target-before) != 5
        or not isinstance(identifier, str) or re.fullmatch(r"[a-f0-9]{32}", identifier) is None
        or (owner is not None and (not isinstance(owner, str) or re.fullmatch(r"[a-f0-9]{32}", owner) is None))):
        return None
    return data


class CircuitCommands:
    def __init__(self):
        self.queue = Queue(maxsize=1)
        self.attempted = deque(maxlen=32)
        self.owners = {}

    def enqueue(self, payload, retained, now):
        data = None if retained else parse(payload, now)
        if data is not None:
            try:
                self.queue.put_nowait(data)
            except Full:
                pass

    def forget(self, regime):
        self.owners.pop(regime, None)

    def verify(self, registers):
        for regime, (_, target) in list(self.owners.items()):
            if registers.get(REGISTERS[regime]) != target:
                self.forget(regime)
        return {regime: identifier for regime, (identifier, _) in self.owners.items()}

    def apply(self, bus, panel, now):
        try:
            data = self.queue.get_nowait()
        except Empty:
            return False
        identifier, regime = data["id"], data["regime"]
        if now >= data["expires"] or identifier in self.attempted:
            return False
        self.attempted.append(identifier)
        address = REGISTERS[regime]
        prior = self.owners.get(regime, (None, None))[0]
        if prior != data["owner"]:
            return False
        circuit = bus.masterReadAnalog(panel, 35, 4, timeout=.4)
        outputs = bus.masterReadAnalog(panel, 427, 2, timeout=.4)
        if not isinstance(circuit, dict) or not isinstance(outputs, dict):
            return False
        mode, pumps, zones = circuit.get(38), outputs.get(427), outputs.get(428)
        if (type(mode) is not int or not 0 <= mode < 65535 or (mode & 0x2F) != 8
            or type(pumps) is not int or not 0 <= pumps < 65535 or pumps & 0x20
            or type(zones) is not int or not 0 <= zones < 65535 or not zones & 0x20
            or circuit.get(address) != data["before"] or time.time() >= data["expires"]):
            return False
        # A failed write is uncertain. Only a later full read can publish an owner.
        self.forget(regime)
        if bus.masterWriteAnalog(panel, address, [data["target"]]):
            self.owners[regime] = (identifier, data["target"])
        return True
