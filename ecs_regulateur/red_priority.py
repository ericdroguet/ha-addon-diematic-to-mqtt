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
                        or type(data.get("on_at")) is not int or data["on_at"] <= 0
                        or (data.get("off_at") is not None and (type(data["off_at"]) is not int
                            or data["off_at"] <= data["on_at"]))):
                    raise ValueError("invalid red ECS journal")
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
        local = datetime.fromtimestamp(now, ZoneInfo("Europe/Paris"))
        end = local.replace(hour=22, minute=0, second=0, microsecond=0).timestamp()
        if not 6 <= local.hour < 22:
            return None
        data = {"id": uuid4().hex, "gate": bridge["gate"], "issued_at": now,
                "deadline": min(end, now + MAX_SECONDS)}
        self.save({"id": data["id"], "on_at": proof["read_at"], "off_at": None})
        return {"topic": topic, "payload": json.dumps(data), "qos": 1, "retain": False}

    def handoff(self, proof, temp, rearm_below):
        """Keep the finishing fuel charge intact, then wait for a new cold draw."""
        if self.invalid:
            return 55, "journal_dérogation_rouge_invalide"
        if self.record is None:
            return None
        bridge = proof.get("ecs_priority_override", {}) if proof else {}
        if (proof is None or self.record["off_at"] is None or proof["read_at"] < self.record["off_at"]
                or type(proof.get("ecs_priority")) is not int or proof["ecs_priority"] not in (1, 2)
                or not isinstance(bridge, dict) or bridge.get("state", "idle") not in TERMINAL):
            return 55, "attente_fin_charge_rouge_et_priorité"
        new_charge = proof["hot_water_pump"] == "on" and proof["read_at"] > self.record["off_at"]
        if not new_charge and (temp is None or temp >= rearm_below):
            return 50, "attente_nouveau_soutirage_après_charge_rouge"
        self.save(None)
        return None
