"""Durable interlock for the verified C channel. A restart never grants a rearm."""

import json
import os
from pathlib import Path
import re
import tempfile


def _id(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value) is not None


class StopLatch:
    def __init__(self, trial_path):
        self.path = trial_path.with_suffix(trial_path.suffix + ".stop") if trial_path is not None else None
        self.record = {}
        self.readable = self.durable = True
        if self.path is None:
            return
        try:
            with self.path.open("rb") as stream:
                raw = stream.read(1025)
            record = json.loads(raw) if len(raw) <= 1024 else None
            if (not isinstance(record, dict) or not _id(record.get("id"))
                    or type(record.get("blocked")) is not bool):
                raise ValueError("invalid stop record")
            if "rearmed_trial_stop" in record and not _id(record["rearmed_trial_stop"]):
                raise ValueError("invalid rearm receipt")
            cancelled = record.get("cancelled")
            if cancelled is not None and (not isinstance(cancelled, dict)
                    or any(not _id(cancelled.get(k)) for k in ("id", "gate", "stop_id"))
                    or type(cancelled.get("return_by")) not in (int, float)
                    or not 0 < cancelled["return_by"] < 1e11):
                raise ValueError("invalid cancelled trial")
            self.record = record
        except FileNotFoundError:
            pass
        except (OSError, ValueError, RecursionError):
            self.readable = self.durable = False

    @property
    def blocked(self):
        return not self.readable or self.record.get("blocked", False)

    def save(self, record):
        if not self.readable:
            return False
        if self.path is not None:
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", dir=self.path.parent, prefix=".stop-",
                                                 delete=False, encoding="ascii") as stream:
                    temporary = Path(stream.name)
                    json.dump(record, stream, allow_nan=False)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self.path)
                parent = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(parent)
                finally:
                    os.close(parent)
            except OSError:
                self.durable = False
                return False
            finally:
                if temporary is not None:
                    try:
                        temporary.unlink(missing_ok=True)
                    except OSError:
                        pass
        self.durable = True
        self.record = record
        return True

    def stop(self, stop_id, pending, *, block_channel=True, no_owned_write=False):
        record = {**self.record, "id": stop_id, "blocked": block_channel, "no_owned_write": no_owned_write}
        if pending and pending.get("operation") == "trial":
            record["cancelled"] = {k: pending[k] for k in ("id", "gate", "return_by")}
            record["cancelled"]["stop_id"] = stop_id
        if not self.save(record):
            self.record = record  # Keep the local fence even on disk failure.

    def recover_trial_stop(self, stop_id):
        # A STOP attached to the durable campaign can survive a failure to save
        # the separate channel lock. Only an explicit later rearm releases it.
        if (_id(stop_id) and self.readable and not self.blocked
                and self.record.get("rearmed_trial_stop") != stop_id):
            self.record = {**self.record, "blocked": True, "id": stop_id, "no_owned_write": False}

    def rearm(self, trial_stop_id):
        if not self.blocked:
            return True  # Historical channel reset, no persisted STOP.
        if not self.durable:
            return False
        record = {**self.record, "blocked": False}
        if _id(trial_stop_id):
            record["rearmed_trial_stop"] = trial_stop_id
        return self.save(record)
