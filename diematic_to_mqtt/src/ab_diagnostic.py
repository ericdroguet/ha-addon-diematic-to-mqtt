"""Read-only A/B and TPC diagnostic for Diematic 3 CTRL 1422.

Sofrel S500 p.4: 289..292 (TPC A/B), 615/617 (calculated A/B).
Use the existing experimental read budget; never queue or write a register.
Unknown/sentinel words remain raw evidence, not temperatures or a proof of
an installed/active circuit.
"""
import json
import time

TOPIC = "diagnostic/abTpc"
BLOCKS = ((289, 4), (615, 3))
CORE = (3, 14, 15, 16, 17, 18, 19, 20, 21, 23, 24, 25, 26, 27, 28, 29, 32, 427, 428)
MODES = {8: "AUTO", 36: "TEMP JOUR", 34: "TEMP NUIT", 4: "PERM JOUR", 2: "PERM NUIT", 1: "ANTIGEL"}
TTL = 420

def word(value):
    return value if type(value) is int and 0 <= value <= 65535 else None

def temp(value, lo=0, hi=1500):
    return value / 10 if word(value) is not None and lo <= value <= hi else None

class ABDiagnostic:
    def __init__(self):
        self.enabled = False
        self.core = {}
        self.core_stamp = None
        self.core_time = None
        self.index = 0
        self.results = {}
        self.failures = {}
        self.retry_at = {}

    def observe_core(self, core):
        if not self.enabled or core.get(3) != 1422:
            self.invalidate()
            return
        now = time.monotonic()
        values = {a: word(core.get(a)) for a in CORE}
        if values != self.core or self.core_stamp is None or now - self.core_stamp >= 60:
            self.core = values
            self.core_stamp = now
            self.core_time = int(time.time())

    def invalidate(self):
        self.core = {}
        self.core_stamp = self.core_time = None
        self.results.clear()
        self.failures.clear()
        self.retry_at.clear()
        self.index = 0

    def poll(self, interface, regulator, logger):
        """One short read inside the caller's existing experimental slot."""
        if not self.enabled or self.core.get(3) != 1422:
            return False
        now = time.monotonic()
        for _ in BLOCKS:
            start, count = BLOCKS[self.index]
            self.index = (self.index + 1) % len(BLOCKS)
            if now >= self.retry_at.get(start, 0):
                break
        else:
            return False
        try:
            reply = interface.masterReadAnalog(regulator, start, count, timeout=0.75)
            valid = isinstance(reply, dict) and all(word(reply.get(a)) is not None for a in range(start, start+count))
        except Exception:
            logger.exception("A/B-TPC diagnostic read failed (%s, %s)", start, count)
            valid = False
        if not valid:
            self.results.pop(start, None)
            failures = self.failures.get(start, 0) + 1
            self.failures[start] = failures
            delay = min(900, 60 * 2 ** min(failures - 1, 4))
            self.retry_at[start] = time.monotonic() + delay
            logger.warning("A/B-TPC diagnostic block %s unavailable; retry in %ss", start, delay)
        else:
            self.failures.pop(start, None)
            self.retry_at.pop(start, None)
            data = {a: reply[a] for a in range(start, start+count)}
            self.results[start] = (time.monotonic(), int(time.time()), data)
            logger.info("A/B-TPC diagnostic read %s: %s", start, data)
        return True

    def messages(self, online):
        now = time.monotonic()
        if not self.enabled or not online or self.core_stamp is None or now-self.core_stamp > 120:
            return {TOPIC: "", TOPIC+"/availability": "Offline"}
        c = self.core
        out = {"read_at": self.core_time, "controller": 1422, "core_raw": {str(k): v for k,v in c.items()}}
        for name, mode, day, night, frost, low_calc, pump in (
            ("a", 17, 14, 15, 16, 21, 427), ("b", 26, 23, 24, 25, 32, 428)
        ):
            raw_mode, raw_pump = c.get(mode), c.get(pump)
            out[name+"_mode_candidate"] = MODES.get(raw_mode & 0x2F) if raw_mode not in (None, 65535) else None
            out[name+"_day_c"] = temp(c.get(day), 100, 300)
            out[name+"_night_c"] = temp(c.get(night), 50, 300)
            out[name+"_antifreeze_c"] = temp(c.get(frost), 5, 200)
            out[name+"_calculated_low_candidate_c"] = temp(c.get(low_calc))
            out[name+"_pump_command"] = bool(raw_pump & 16) if raw_pump not in (None, 65535) else None
        for start, count in BLOCKS:
            entry = self.results.get(start)
            prefix = "tpc" if start == 289 else "calculated"
            data = entry[2] if entry and now-entry[0] < TTL else {}
            out[prefix+"_read_at"] = entry[1] if data else None
            out[prefix+"_raw"] = {str(a): data.get(a) for a in range(start,start+count)}
            if start == 289:
                for k, a in (("tpc_a_day",289),("tpc_a_night",290),("tpc_b_day",291),("tpc_b_night",292)):
                    # Table lists 15..90 °C. 0/FFFF encoding for NON is not proven.
                    out[k+"_c"] = temp(data.get(a), 150, 900)
            else:
                out["a_calculated_615_c"] = temp(data.get(615))
                out["b_calculated_617_c"] = temp(data.get(617))
        return {TOPIC: json.dumps(out, separators=(",",":")), TOPIC+"/availability": "Online"}
