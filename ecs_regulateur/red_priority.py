"""Request a single bridge-owned override and hold mixed heat through handoff."""

from datetime import datetime
import json
import os
from pathlib import Path
import re
import tempfile
from uuid import uuid4
from zoneinfo import ZoneInfo

PROOF = "sensor.diematic_read_confirmation"
MAX_SECONDS = 30 * 60  # Same hard limit as the bridge.
FRESH_SECONDS = 120
TOPIC_SUFFIX = "/advanced/60/temporary/set"
TERMINAL = ("idle", "restored", "relative_observed", "external", "rejected")


def identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value) is not None


def hp_deadline(now):
    local = datetime.fromtimestamp(now, ZoneInfo("Europe/Paris"))
    if not 6 <= local.hour < 22:
        return None
    end = local.replace(hour=22, minute=0, second=0, microsecond=0).timestamp()
    return min(end, now+MAX_SECONDS)


def bridge_reading(records, now):
    item = records.get(PROOF, {})
    attrs = item.get("attributes")
    if not isinstance(attrs, dict):
        return None
    at = attrs.get("read_at")
    if (type(at) is not int or item.get("state") != str(at) or not 0 <= now-at <= FRESH_SECONDS
            or attrs.get("hot_water_pump") not in ("on", "off")):
        return None
    return attrs


def relative_confirmed(proof):
    if proof is None or type(proof.get("ecs_priority")) is not int or proof["ecs_priority"] != 1:
        return False
    bridge = proof.get("ecs_priority_override", {})
    return isinstance(bridge, dict) and bridge.get("state", "idle") in TERMINAL


class RedPriority:
    def __init__(self, path, enabled):
        self.path = Path(path)
        self.enabled = enabled
        self.record = None
        self.invalid = False
        self.latest = None
        try:
            data = json.loads(self.path.read_text())
            if data is not None:
                if (not isinstance(data, dict) or not identifier(data.get("id"))
                        or type(data.get("on_at")) is not int or not 0 < data["on_at"] < 1e11
                        or (data.get("off_at") is not None and (type(data["off_at"]) is not int
                            or data["off_at"] <= data["on_at"]))):
                    raise ValueError("invalid red ECS journal")
                if "issued_at" in data:
                    issued = data["issued_at"]
                    if (type(issued) not in (int, float) or not 0 < issued < 1e11
                            or issued > data["on_at"] + FRESH_SECONDS):
                        raise ValueError("invalid red ECS request time")
                    lower, upper = issued, issued + MAX_SECONDS
                else:
                    # The request could be newer than the first pump report. Keep any stored deadline.
                    data.setdefault("deadline", hp_deadline(data["on_at"]) or data["on_at"])
                    lower, upper = 0, data["on_at"] + FRESH_SECONDS + MAX_SECONDS
                deadline = data.get("deadline")
                if type(deadline) not in (int, float) or not lower < deadline <= upper:
                    raise ValueError("invalid red ECS deadline")
                self.record = data
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            self.invalid = True

    def save(self, data):
        fd, tmp = tempfile.mkstemp(prefix=".red-priority-", dir=self.path.parent)
        try:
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
        finally:
            Path(tmp).unlink(missing_ok=True)
        self.record = data

    def observe(self, records, now):
        proof = bridge_reading(records, now)
        if proof is None or self.latest is not None and proof["read_at"] < self.latest:
            return None
        at = proof["read_at"]
        self.latest = at
        if self.record and self.record["off_at"] is None and at > self.record["on_at"]:
            field = "on_at" if proof["hot_water_pump"] == "on" else "off_at"
            self.save({**self.record, field: at})
        return proof

    def request(self, proof, now):
        if (not self.enabled or self.invalid or proof is None or proof["hot_water_pump"] != "on"
                or not 0 <= now-proof["read_at"] <= FRESH_SECONDS
                or self.record and (self.record["off_at"] is None or proof["read_at"] <= self.record["off_at"])):
            return None
        bridge = proof.get("ecs_priority_override")
        topic = proof.get("ecs_priority_command_topic")
        if (not isinstance(bridge, dict) or bridge.get("ready") is not True
                or not identifier(bridge.get("gate")) or type(bridge.get("value")) is not int
                or bridge["value"] != 1 or not isinstance(topic, str) or not topic.endswith(TOPIC_SUFFIX)
                or len(topic) <= len(TOPIC_SUFFIX) or any(c in "#+" or ord(c) < 32 for c in topic)):
            return None
        deadline = hp_deadline(now)
        if deadline is None:
            return None
        data = {"id": uuid4().hex, "gate": bridge["gate"], "issued_at": now,
                "deadline": deadline}
        self.save({"id": data["id"], "issued_at": now, "on_at": proof["read_at"],
                   "off_at": None, "deadline": deadline})
        return {"topic": topic, "payload": json.dumps(data), "qos": 1, "retain": False}

    def handoff(self, proof, now, temp, rearm_below):
        """An expired or ended red charge falls back to fuel at 50 °C."""
        if self.invalid:
            return "red_incident", 50, "journal_dérogation_rouge_invalide"
        relative = relative_confirmed(proof)
        if self.record is None:
            if self.enabled and not relative:
                return "red_incident", 50, "priorité_relative_non_confirmée"
            return None
        off_at = self.record["off_at"]
        if off_at is None and now < self.record["deadline"]:
            return "red_handoff", 55, "attente_fin_charge_rouge"
        if not relative or off_at is None or proof["read_at"] < off_at:
            return "red_incident", 50, "retour_priorité_relative_ou_fin_charge_non_confirmé"
        new_charge = proof["hot_water_pump"] == "on" and proof["read_at"] > off_at
        if not new_charge and (temp is None or temp >= rearm_below):
            return "red_handoff", 50, "attente_nouveau_soutirage_après_charge_rouge"
        self.save(None)
        return None
