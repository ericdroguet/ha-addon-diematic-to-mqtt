"""One optional, bridge-owned circuit C trial. No scheduler or transport of its own."""

import json
import math
import os
from pathlib import Path
import tempfile
import time
from uuid import uuid4


MAX_SECONDS = 90 * 60
READBACK_SECONDS = 120
BASELINE, TARGET = 230, 225
IN_FLIGHT = {"awaiting_start", "active", "return_pending", "awaiting_return"}
RETURN_SOURCES = ("bridge_deadline", "controller_return", "operator_stop")
LOSS_REASONS = {"manual_intervention", "manual_mode_command", "register_changed", "native_regime_changed",
                "readback_timeout", "readback_mismatch", "receipt_journal_unavailable", "write_not_acknowledged",
                "start_not_issued", "ownership_lost"}


def _id(value):
    return isinstance(value, str) and len(value) == 32 and all(c in "0123456789abcdef" for c in value)


def _register(value):
    # 0xffff is the native invalid register sentinel, not a manual setpoint.
    return type(value) is int and 0 <= value < 65535


def _time(value):
    return type(value) in (int, float) and 0 < value < 1e11 and math.isfinite(value)


def _sync_directory(path):
    directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


class TrialGuard:
    def __init__(self, path):
        self.path = Path(path) if path is not None else None
        self.detail = {"state": "idle"}
        self.end_mono = self.verify_until = self.verify_mono = None
        self.stop_gate = self.last_io_at = None
        if self.path is not None:
            try:
                # Existence consumes the campaign. The marker is never an owner.
                with self.path.open("rb") as stream:
                    raw = stream.read(513)
                marker = json.loads(raw) if len(raw) <= 512 else None
                if (not isinstance(marker, dict) or marker.get("phase") not in ("intent", "unverified", "restored")
                        or not _id(marker.get("id")) or not _id(marker.get("gate"))
                        or marker.get("baseline") != BASELINE or not _time(marker.get("return_by"))):
                    raise ValueError("invalid marker")
                self.detail = {k: marker[k] for k in ("id", "gate", "return_by")}
                if "stop_id" in marker:
                    if not _id(marker["stop_id"]) or marker["stop_id"] == marker["id"]:
                        raise ValueError("invalid stop identity")
                    self.detail["stop_id"] = marker["stop_id"]
                if marker["phase"] == "restored" and marker.get("ownership_version") != 2:
                    self.detail.update(state="unverified", reason="pre_v2_receipt")
                elif marker["phase"] == "unverified":
                    if marker.get("reason") not in LOSS_REASONS:
                        raise ValueError("invalid loss reason")
                    self.detail.update(state="unverified", reason=marker["reason"])
                    if type(marker.get("value")) is int:
                        self.detail["value"] = marker["value"]
                elif marker["phase"] == "intent":
                    self.detail.update(state="unverified", reason="bridge_restart")
                else:
                    if (not _id(marker.get("return_id")) or marker["return_id"] == marker["id"]
                            or marker.get("source") not in RETURN_SOURCES or not _time(marker.get("confirmed_at"))
                            or type(marker.get("value")) is not int or marker["value"] != BASELINE):
                        raise ValueError("invalid terminal receipt")
                    self.detail.update({k: marker[k] for k in ("return_id", "source", "confirmed_at", "value")})
                    self.historical("bridge_restart_after_confirmation")
            except FileNotFoundError:
                pass
            except (OSError, ValueError, RecursionError):
                self.detail = {"state": "unverified", "reason": "journal_unavailable"}

    @property
    def state(self):
        return self.detail["state"]

    def reserve(self, request):
        self.detail = {k: request[k] for k in ("id", "gate", "return_by")}
        record = {**self.detail, "phase": "intent", "baseline": BASELINE, "ownership_version": 2}
        # Never overwrite or remove this marker, including after an ambiguous ACK.
        try:
            with open(self.path, "x", encoding="ascii",
                      opener=lambda name, flags: os.open(name, flags, 0o600)) as stream:
                json.dump(record, stream)
                stream.flush()
                os.fsync(stream.fileno())
            _sync_directory(self.path.parent)
        except OSError:
            self.detail.update(state="unverified", reason="journal_unavailable")
            return False
        self.end_mono = request["_end_mono"]
        return True

    def store_phase(self, phase, **fields):
        # Only update the marker of this campaign. A failed update leaves the
        # original intent consumed, so a restart cannot recover ownership.
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False,
                                             prefix=".circuit-c-", encoding="ascii") as stream:
                temporary = Path(stream.name)
                record = {key: self.detail[key] for key in ("id", "gate", "return_by")}
                if "stop_id" in self.detail:
                    record["stop_id"] = self.detail["stop_id"]
                record.update(phase=phase, baseline=BASELINE, ownership_version=2, **fields)
                json.dump(record, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            _sync_directory(self.path.parent)
            return True
        except OSError:
            return False
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    def accept_stop(self, stop_id, gate):
        self.stop_gate = gate
        self.detail["stop_id"] = stop_id
        # The local return remains due even if this diagnostic update fails.
        # A failed terminal receipt can never be reported as restored.
        self.store_phase("intent")

    def historical(self, reason):
        self.detail.update(state="restored_history", historical=True, reason=reason)

    def uncertain(self, bridge, reason, value=None):
        value = value if _register(value) else None
        self.detail.update(state="unverified", reason=reason, value=value)
        self.store_phase("unverified", reason=reason, value=value)
        bridge.owner = bridge.baseline = None
        if bridge.stop or bridge.stopped:
            bridge.finish_stop("unverified", value)

    def observed(self, bridge, registers, native_day):
        if self.state == "restored":
            actual = registers.get(35)
            if type(actual) is int and 0 <= actual < 65535 and actual != BASELINE:
                self.historical("subsequent_register_change")
        if self.state in IN_FLIGHT:
            actual, mode = registers.get(35), registers.get(38)
            expected = BASELINE if self.state == "awaiting_return" else TARGET
            if _register(actual) and actual != expected:
                self.uncertain(bridge, "register_changed", actual)
            elif type(mode) is int and 0 <= mode < 65535 and not native_day(mode):
                self.uncertain(bridge, "native_regime_changed", actual)

    def readback(self, bridge, bus, panel, now):
        if now > self.verify_until or time.monotonic() > self.verify_mono:
            self.uncertain(bridge, "readback_timeout")
            return True
        try:
            read = bus.masterReadAnalog(panel, 35, 1, timeout=.4)
            actual = read.get(35) if isinstance(read, dict) else None
        except Exception:
            actual = None
        if not _register(actual):
            return False  # retry only the read in a later master window
        if time.time() > self.verify_until or time.monotonic() > self.verify_mono:
            self.uncertain(bridge, "readback_timeout")
            return True
        self.last_io_at = max(self.last_io_at or 0, time.time())
        if type(actual) is not int or actual != (TARGET if self.state == "awaiting_start" else BASELINE):
            self.uncertain(bridge, "readback_mismatch", actual if type(actual) is int else None)
        elif self.state == "awaiting_start":
            bridge.owner = (self.detail["id"], TARGET)
            self.detail.update(state="active", value=TARGET)
        else:
            confirmed_at = time.time()
            if not self.store_phase("restored", return_id=self.detail["return_id"], source=self.detail["source"],
                                    value=BASELINE, confirmed_at=confirmed_at):
                self.uncertain(bridge, "receipt_journal_unavailable", actual)
                return True
            self.detail.update(state="restored", value=BASELINE, confirmed_at=confirmed_at)
            bridge.owner = bridge.baseline = None
            if bridge.stop or bridge.stopped:
                bridge.finish_stop("confirmed", BASELINE)
        return True

    def write_once(self, bridge, bus, panel, now, target):
        # Latch before the I/O. A timeout can mean the actuator accepted the write.
        self.detail["state"] = "awaiting_start" if target == TARGET else "awaiting_return"
        self.last_io_at = max(self.last_io_at or 0, time.time())
        self.verify_until = now + READBACK_SECONDS
        self.verify_mono = time.monotonic() + READBACK_SECONDS
        try:
            ack = bus.masterWriteAnalog(panel, 35, [target])
        except Exception:
            ack = False
        if not ack:
            self.uncertain(bridge, "write_not_acknowledged")
        else:
            self.readback(bridge, bus, panel, time.time())
        return True

    def start(self, bridge, request, bus, panel, now):
        if (self.path is None or self.state != "idle" or bridge.stopped or bridge.owner is not None
                or bridge.baseline is not None or request["gate"] != bridge.gate
                or now >= min(request["expires"], request["return_by"])
                or time.monotonic() >= min(request["_expires_mono"], request["_end_mono"])):
            return False
        try:
            actual, safe, _ = bridge.read_trial_guard(bus, panel)
        except Exception:
            return False
        if actual != BASELINE or not safe or not self.reserve(request):
            return False
        # Disk sync can take time. Re-read after reserving and check both clocks.
        try:
            actual, safe, _ = bridge.read_trial_guard(bus, panel)
        except Exception:
            actual, safe = None, False
        if (actual != BASELINE or not safe or time.time() >= min(request["expires"], request["return_by"])
                or time.monotonic() >= min(request["_expires_mono"], self.end_mono)):
            self.uncertain(bridge, "start_not_issued", actual)
            return True
        bridge.baseline = BASELINE
        return self.write_once(bridge, bus, panel, now, TARGET)

    def service(self, bridge, bus, panel, now, request, native_day):
        """Called only inside the existing guarded master window, under the bridge lock."""
        if self.state in ("awaiting_start", "awaiting_return"):
            return self.readback(bridge, bus, panel, now)
        if self.state == "unverified":
            if bridge.stop:
                bridge.finish_stop("unverified")
                return True
            return False
        if self.state not in ("active", "return_pending"):
            return None  # legacy handler may process a different operation
        if self.state == "active":
            source = return_id = None
            if bridge.stop:
                source, return_id = "operator_stop", bridge.stop["id"]
            elif now >= self.detail["return_by"] or time.monotonic() >= self.end_mono:
                source, return_id = "bridge_deadline", uuid4().hex
            elif (request and request.get("operation", "step") == "step"
                  and request.get("owner") == self.detail["id"] and request["before"] == TARGET
                  and request["target"] == BASELINE and now < request["expires"]):
                source, return_id = "controller_return", request["id"]
            if source is None:
                return False
            self.detail.update(state="return_pending", source=source, return_id=return_id)
            # Once a valid early return or deadline is latched, only a safe
            # native master window can complete this bridge-owned obligation.
        if bridge.owner != (self.detail["id"], TARGET) or bridge.gate != (self.stop_gate or self.detail["gate"]):
            self.uncertain(bridge, "ownership_lost")
            return True
        try:
            actual, safe, mode = bridge.read_trial_guard(bus, panel)
        except Exception:
            return False
        if _register(actual) and actual != TARGET:
            self.uncertain(bridge, "register_changed", actual)
            return True
        if type(mode) is int and 0 <= mode < 65535 and not native_day(mode):
            self.uncertain(bridge, "native_regime_changed", actual)
            return True
        if not safe or actual != TARGET:
            return False  # wait for a safe native read; leave the register alone
        return self.write_once(bridge, bus, panel, now, BASELINE)
