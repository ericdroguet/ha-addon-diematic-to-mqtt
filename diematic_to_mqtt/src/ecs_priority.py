"""Opt-in manual command for the Diematic 3 ECS priority. No automatic writes."""
from threading import Lock
import logging
import time

ADDRESS = 60
TOPIC = "advanced/60"
WRITE_AVAILABILITY = TOPIC + "/write_availability"
COMMAND = TOPIC + "/set"
FRESH_SECONDS = 150
COMMAND_SECONDS = 30
WRITABLE = (0, 1)
logger = logging.getLogger(__name__)


def valid(value):
    return type(value) is int and value in WRITABLE


class EcsPriority:
    def __init__(self):
        self.enabled = False
        self.lock = Lock()
        self.sample = None
        self.pending = None
        self.expected = None
        self.blocked = False

    def _ready(self, now):
        return (self.enabled and not self.blocked and self.expected is None
                and self.pending is None and self.sample is not None
                and 0 <= now - self.sample[1] < FRESH_SECONDS)

    def ready(self):
        with self.lock:
            return self._ready(time.monotonic())

    def observe(self, actual):
        with self.lock:
            if not self.enabled:
                return
            now = time.monotonic()
            self.sample = (actual, now) if valid(actual) else None
            if self.pending is not None and (actual != self.pending[0] or now >= self.pending[2]):
                self.pending = None
                logger.warning("ECS priority: pending command dropped; setting changed or expired")
            if self.expected is not None:
                target, deadline, acknowledged = self.expected
                self.expected = None
                if acknowledged and now < deadline and actual == target:
                    logger.info("ECS priority confirmed by Diematic readback: %s", actual)
                else:
                    self.blocked = True
                    logger.warning("ECS priority not confirmed; check panel (expected=%s, read=%s)",
                                   target, actual)

    def invalidate(self):
        with self.lock:
            self.pending = None
            self.sample = None
            if self.expected is not None:
                self.blocked = True
                self.expected = None
                logger.warning("ECS priority verification interrupted; check panel")

    def enqueue(self, payload, retained):
        # Accept the integer payload sent by MQTT Number, not arbitrary Modbus.
        if retained or not isinstance(payload, bytes) or payload not in (b"0", b"1", b"0.0", b"1.0"):
            return False
        with self.lock:
            now = time.monotonic()
            if not self._ready(now):
                return False
            before = self.sample[0]
            target = int(payload[:1])
            if before == target:
                return False
            self.pending = (before, target, now + COMMAND_SECONDS)
            return True

    def apply(self, bus, panel, master_started):
        """Use the existing serialized master window. Return whether to refresh."""
        with self.lock:
            if self.pending is None or time.time() - master_started > 0.6:
                return False
            (before, target, deadline), self.pending = self.pending, None
            if not self._ready(time.monotonic()) or time.monotonic() >= deadline:
                return False
            try:
                reply = bus.masterReadAnalog(panel, ADDRESS, 1, timeout=.4)
                actual = reply.get(ADDRESS) if isinstance(reply, dict) else None
            except Exception:
                actual = None
            self.sample = (actual, time.monotonic()) if valid(actual) else None
            if (not valid(actual) or actual != before or time.monotonic() >= deadline
                    or time.time() - master_started > 1.0):
                logger.warning("ECS priority: fresh preflight rejected the command")
                return True
            acknowledged = False
            try:
                acknowledged = bool(bus.masterWriteAnalog(panel, ADDRESS, [target]))
            except Exception:
                logger.exception("ECS priority write outcome unknown; no retry")
            self.sample = None
            self.expected = (target, deadline, acknowledged)
            return True
