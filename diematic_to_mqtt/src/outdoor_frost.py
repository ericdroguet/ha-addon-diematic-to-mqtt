"""One manual return to the GT 220 factory outdoor frost threshold."""
import threading
import time


class OutdoorFrost:
    def __init__(self):
        self.enabled = False
        self.lock = threading.RLock()
        self.pending = None
        self.used = False
        self.awaiting = False

    def cancel(self):
        with self.lock:
            self.pending = None

    def observe(self, registers, logger):
        with self.lock:
            if self.awaiting:
                self.awaiting = False
                if registers.get(9) == 30:
                    logger.info("HORS GEL EXT 3 C confirmed by full scan")
                else:
                    logger.warning("HORS GEL EXT unconfirmed, raw %s; no retry", registers.get(9))

    def ready(self, panel):
        r = panel.registers
        return (self.enabled and not self.used and panel.availability
                and panel.last_complete_read_at is not None
                and 0 <= time.time() - panel.last_complete_read_at < 25
                and r.get(3) == 1422 and r.get(9) == 100
                and 0 <= r.get(427, -1) < 65535 and not r[427] & 0x4c
                and 0 < r.get(75, 0) <= 700)

    def queue(self, panel, message):
        with self.lock:
            if (message.retain or message.dup or self.pending is not None
                    or not self.ready(panel)):
                return False
            try:
                action, stamp = message.payload.split(b':')
                if action != b'10-to-3' or not stamp.isdigit() or not 0 <= time.time()-int(stamp) < 20:
                    return False
            except (TypeError, ValueError, OverflowError):
                return False
            self.pending = time.monotonic()
            return True

    def apply(self, panel):
        with self.lock:
            if self.pending is None or time.time()-panel.masterTime > 0.6:
                return False
            queued, self.pending = self.pending, None
            if time.monotonic()-queued > 25 or not self.ready(panel):
                return False
            bus, addr = panel.modBusInterface, panel.regulatorAddress
            try:
                fresh = bus.masterReadAnalog(addr, 3, 7, timeout=0.75)
                if (not isinstance(fresh, dict) or fresh.get(3) != 1422 or fresh.get(9) != 100
                        or time.time()-panel.masterTime > 1.4 or not self.ready(panel)):
                    return False
                self.used = self.awaiting = True
                if not bus.masterWriteAnalog(addr, 9, [30]):
                    panel.logger.warning("HORS GEL EXT missing acknowledgement; no retry")
            except Exception:
                panel.logger.exception("HORS GEL EXT transaction interrupted; no retry")
            return self.used
