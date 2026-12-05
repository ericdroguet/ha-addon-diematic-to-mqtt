"""Pure, read-only ECS policy. Decisions are proposals, never actuator commands."""
from dataclasses import dataclass, asdict
from math import isfinite
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

@dataclass(frozen=True)
class Settings:
    fuel_target: int = 50
    electric_target: int = 55
    electric_max_minutes: int = 120
    rearm_below: int = 48

    def __post_init__(self):
        if not (self.fuel_target == 50 and self.electric_target == 55
                and 1 <= self.electric_max_minutes <= 120
                and 40 <= self.rearm_below < self.fuel_target):
            raise ValueError("Paramètres ECS hors limites")

@dataclass
class Cycle:
    phase: str = "locked"
    deadline: float | None = None
    started: float | None = None
    reason: str = "attente nouveau cycle"
    offpeak_slot: str | None = None
    resumed: bool = False
    suspended_at: float | None = None

@dataclass(frozen=True)
class Proposal:
    phase: str
    fuel_target: int
    electric: bool
    reason: str
    remaining_seconds: int = 0

def evaluate(cycle, settings, *, now, temp, color, period, pump, allowed):
    """Mutate simulated cycle only; an interrupted complement is not restarted."""
    valid = (isinstance(temp, (float, int)) and not isinstance(temp, bool)
             and isfinite(temp) and 0 <= temp <= 95
             and color in ("bleu", "blanc", "rouge")
             and period in ("hp", "hc") and pump in ("on", "off")
             and allowed is True)
    permitted = valid and (color != "rouge" or period == "hc")
    target = settings.fuel_target if permitted else settings.electric_target
    # The physical Diematic setpoint has 5-degree steps; never propose e.g. 53.
    target = 50 if permitted else 55
    def lock(reason):
        cycle.phase, cycle.reason = "locked", reason
        cycle.deadline = cycle.started = None
        return Proposal("locked", target, False, reason)
    if not valid:
        return lock("données indisponibles ou pilotage non autorisé")
    if not permitted:
        return lock("rouge HP : fioul 55 °C")
    if cycle.phase == "electric":
        if (cycle.deadline is None or cycle.started is None or now < cycle.started
                or cycle.deadline <= now
                or now - cycle.started >= settings.electric_max_minutes * 60):
            return lock("durée électrique maximale")
        if temp >= settings.electric_target:
            return lock("cible électrique atteinte")
        if temp < settings.rearm_below or pump == "on":
            return lock("nouveau soutirage ou pompe ECS active : complément interrompu")
        return Proposal("electric", target, True, "complément simulé",
                        max(0, int(min(cycle.deadline, cycle.started + settings.electric_max_minutes * 60) - now)))
    if temp < settings.rearm_below:
        cycle.phase, cycle.reason = "fuel", "nouvelle recharge"
    if cycle.phase == "fuel":
        if temp >= settings.electric_target:
            return lock("cible déjà atteinte")
        if temp >= settings.fuel_target and pump == "off":
            cycle.phase = "electric"
            cycle.started = now
            cycle.resumed = False
            cycle.suspended_at = None
            cycle.deadline = now + settings.electric_max_minutes * 60
            cycle.reason = "début complément simulé"
            return Proposal("electric", target, True, cycle.reason, settings.electric_max_minutes * 60)
        return Proposal("fuel", target, False, "attente 50 °C et fin pompe ECS")
    return Proposal("locked", target, False, cycle.reason)

def resume_budget(cycle, settings, now, temp, pump, color, period):
    """Keep the original wall-clock deadline, including all downtime."""
    return (cycle.resumed is False and cycle.started is not None
            and cycle.deadline is not None
            and isfinite(cycle.started) and isfinite(cycle.deadline)
            and cycle.started <= now
            and now + 60 < min(cycle.deadline, cycle.started + settings.electric_max_minutes * 60)
            and 50 <= temp < settings.electric_target
            and pump == "off" and color in ("bleu", "blanc", "rouge")
            and period in ("hp", "hc") and not (color == "rouge" and period == "hp"))


def suspend_network(cycle, settings, *, now, temp, pump, color, period):
    if cycle.phase not in ("electric", "suspended") or not resume_budget(
            cycle, settings, now, temp, pump, color, period):
        return False
    if cycle.phase == "electric":
        cycle.phase = "suspended"
        cycle.suspended_at = now
        cycle.reason = "complément suspendu : communication Legrand"
    return True


def resume_ready(cycle, records, now):
    """Require fresh OFF and zero power after outage, no pending cut or timer."""
    if cycle.phase != "suspended" or cycle.suspended_at is None:
        return False
    try:
        for entity in ("switch.chauffe_eau", "sensor.chauffe_eau_puissance"):
            r = records[entity]
            stamp = datetime.fromisoformat(r.get("last_reported") or r["last_updated"]).timestamp()
            if not (cycle.suspended_at <= stamp <= now and now - stamp <= 180):
                return False
        return (records["switch.chauffe_eau"]["state"] == "off"
                and float(records["sensor.chauffe_eau_puissance"]["state"]) == 0
                and records["timer.ecs_hybride_limite"]["state"] == "idle"
                and records["timer.ecs_netatmo_pause_coupure"]["state"] == "idle"
                and records["script.ecs_netatmo_coupure"]["state"] == "off")
    except (ValueError, KeyError, TypeError, OverflowError):
        return False


def offpeak_window(now):
    local = datetime.fromtimestamp(now, ZoneInfo("Europe/Paris"))
    if 6 <= local.hour < 22:
        return None
    start = local.replace(hour=22, minute=0, second=0, microsecond=0)
    if local.hour < 6:
        start -= timedelta(days=1)
    return start

def rearm_offpeak(cycle, records, *, now, temp):
    """One additional fresh complement per HC window, never a retry of an attempted one."""
    if cycle.phase != "locked" or cycle.reason not in (
            "attente nouveau cycle", "désactivé ou garde-fou",
            "redémarrage : ancien complément non repris", "rouge HP : fioul 55 °C"):
        return False
    if not 48 <= temp < 55:
        return False
    try:
        start = offpeak_window(now)
        if start is None or cycle.offpeak_slot == start.date().isoformat():
            return False
        if records["sensor.calendrier_tempo_periode"]["state"] != "hc":
            return False
        if records["switch.chauffe_eau"]["state"] != "off" or records["timer.ecs_hybride_limite"]["state"] != "idle":
            return False
        if float(records["sensor.chauffe_eau_puissance"]["state"]) != 0:
            return False
        if records["timer.ecs_netatmo_pause_coupure"]["state"] != "idle" or records["script.ecs_netatmo_coupure"]["state"] != "off":
            return False
        last_start = float(records["input_datetime.ecs_debut_chauffe"]["attributes"]["timestamp"])
        if not isfinite(last_start) or not 0 <= last_start < start.timestamp():
            return False
        cycle.offpeak_slot = start.date().isoformat()
        cycle.phase, cycle.reason = "fuel", "nouveau complément HC"
        return True
    except (ValueError, KeyError, TypeError, OverflowError):
        return False

def fresh_temperature(records, now):
    """The bridge emits changed values only; the panel clock is the shared poll heartbeat."""
    try:
        item = records["sensor.hot_water_temp"]
        clock = records["sensor.heater_datetime"]
        def age(record):
            return now - datetime.fromisoformat(record.get("last_reported") or record["last_updated"]).timestamp()
        value = float(item["state"])
        if not isfinite(value) or not 0 <= value <= 95:
            return None
        # A valid advancing panel clock is refreshed by the same successful read
        # as ECS; never substitute a different unrelated integration's heartbeat.
        if not 0 <= age(clock) <= 120:
            return None
        from zoneinfo import ZoneInfo
        panel_time = datetime.strptime(clock["state"], "%d/%m/%Y %H:%M").replace(tzinfo=ZoneInfo("Europe/Paris")).timestamp()
        if not -60 <= now - panel_time <= 180:
            return None
        return value
    except (ValueError, TypeError, KeyError, OverflowError):
        return None

def unused_recharge(records, history, *, now, threshold=48):
    """Legacy migration only: require recorded cold sample after both last OFF/idle transitions."""
    try:
        sw, timer = records["switch.chauffe_eau"], records["timer.ecs_hybride_limite"]
        if sw["state"] != "off" or timer["state"] != "idle":
            return False
        if float(records["sensor.chauffe_eau_puissance"]["state"]) != 0:
            return False
        def stamp(value):
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        cutoff = max(stamp(sw["last_changed"]), stamp(timer["last_changed"]), now - 10800)
        cold = None
        for item in history:
            try:
                value = float(item["state"])
                when = stamp(item.get("last_changed") or item["last_updated"])
            except (KeyError, ValueError, TypeError):
                continue
            if not cutoff < when <= now:
                continue
            if value >= 55:
                cold = None
            elif 0 <= value < threshold:
                cold = when
        return cold is not None
    except (KeyError, ValueError, TypeError):
        return False

def restore(data, now, settings):
    """Corrupt/expired/reversed clock state fails closed."""
    try:
        c = Cycle(**data)
        if c.phase not in ("locked", "fuel", "electric"):
            raise ValueError("phase")
        if c.phase == "electric":
            if not (isinstance(c.started, (int, float)) and isinstance(c.deadline, (int, float))
                    and isfinite(c.started) and isfinite(c.deadline)
                    and c.started <= now < c.deadline
                    and c.deadline <= c.started + 7200
                    and now < c.started + settings.electric_max_minutes * 60):
                return Cycle(reason="complément expiré au redémarrage")
        return c
    except (TypeError, ValueError):
        return Cycle(reason="état persistant invalide")


@dataclass
class HeatBudget:
    """One wall-clock allowance per recharge; persists across network/app interruptions."""
    started: float | None = None
    deadline: float | None = None
    finished: bool = False
    slot: str | None = None
    outcome: str | None = None

    def reset(self):
        self.started = self.deadline = None
        self.finished = False
        self.outcome = None

def budget_decision(b, settings, *, now, temp, color, period, pump, valid):
    """No historical error latch: a live guard simply suspends the current allowance."""
    if not valid:
        return Proposal("suspended", 55, False, "attente conditions valides")
    if color == "rouge" and period == "hp":
        return Proposal("fuel", 55, False, "rouge HP")
    slot = offpeak_window(now)
    slot_id = slot.date().isoformat() if slot else None
    if temp < settings.rearm_below and (b.deadline is None or b.finished or now >= b.deadline):
        b.reset()
        b.slot = slot_id or b.slot
    elif slot_id and b.slot != slot_id and (b.finished or b.deadline is None or now >= b.deadline):
        # A new night permits one fresh recharge, never extends a running allowance.
        b.reset()
        b.slot = slot_id
    if b.outcome == "complete":
        if b.deadline is None and temp <= settings.fuel_target:
            b.reset()
        else:
            return Proposal("complete", 50, False, "attente prochaine recharge")
    if b.outcome == "expired" or (b.deadline is not None and (
        b.started is None or now < b.started
        or now >= min(b.deadline, b.started + settings.electric_max_minutes * 60)
    )):
        b.finished = True
        b.outcome = "expired"
        return Proposal("expired", 55, False, "durée maximale atteinte")
    if temp >= settings.electric_target:
        b.finished = True
        b.outcome = "complete"
        b.slot = slot_id or b.slot
        return Proposal("complete", 50, False, "55 °C atteints")
    if b.finished:
        if temp <= settings.fuel_target and b.deadline is None:
            b.reset()
        else:
            return Proposal("complete", 50, False, "attente prochaine recharge")
    if temp < settings.fuel_target or pump != "off":
        return Proposal("fuel", 50, False, "attente 50 °C et pompe arrêtée")
    if b.deadline is not None and min(b.deadline, b.started + settings.electric_max_minutes * 60) - now <= 60:
        b.finished = True
        b.outcome = "expired"
        return Proposal("expired", 55, False, "durée restante insuffisante")
    return Proposal("electric", 50, True, "complément requis",
                    int(b.deadline - now) if b.deadline is not None else settings.electric_max_minutes * 60)

def recover_timer(history, now, settings):
    """One-time migration, only on proven active timer and recorded network interruption."""
    try:
        by_id = {rows[0].get("entity_id"): rows for rows in history if rows}
        if all(e in by_id for e in ("timer.ecs_hybride_limite", "switch.chauffe_eau", "sensor.hot_water_temp")):
            timers, switches, temperatures = (by_id[e] for e in ("timer.ecs_hybride_limite", "switch.chauffe_eau", "sensor.hot_water_temp"))
        else:
            timers, switches, temperatures = history
        active = [r for r in timers if r["state"] == "active"]
        if not active:
            return None
        row = active[-1]
        stamp = lambda r: datetime.fromisoformat(r.get("last_changed") or r["last_updated"]).timestamp()
        start = stamp(row)
        deadline = datetime.fromisoformat(row["attributes"]["finishes_at"]).timestamp()
        if not start <= now < deadline <= start + settings.electric_max_minutes * 60:
            return None
        if not any(r["state"] == "on" and start <= stamp(r) < deadline for r in switches):
            return None
        if not any(r["state"] in ("unknown", "unavailable") and start < stamp(r) < deadline for r in switches):
            return None
        if any(float(r["state"]) >= 55 for r in temperatures
               if stamp(r) >= start and r["state"] not in ("unknown", "unavailable")):
            return None
        slot = offpeak_window(start)
        return HeatBudget(started=start, deadline=deadline, slot=slot.date().isoformat() if slot else None)
    except (ValueError, KeyError, TypeError, IndexError, OverflowError):
        return None
