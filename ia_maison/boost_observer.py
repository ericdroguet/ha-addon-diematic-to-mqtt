"""Chronological, room-local sampling; never issues or extends a command."""
from collections import deque


POST_SECONDS = 90 * 60
MAX_GAP = 12 * 60
ANCHOR_WINDOW = 6 * 60
PER_ROOM_KIND = 8


def same_conditions(first, sample):
    return (first["guard"] == sample["guard"]
            and first["context"]["gains"] == sample["context"]["gains"]
            and first["context"]["heat"] == sample["context"]["heat"]
            and abs(first["context"]["outside"] - sample["context"]["outside"]) <= 2
            and abs(first["context"]["supply"] - sample["context"]["supply"]) <= 5)


def finished(track, now, reason=None):
    episode = {key: track[key] for key in
               ("kind", "start", "sent_at", "confirmed_at", "returned_at", "context", "samples", "confirmed", "planned_minutes")
               if key in track}
    episode.update(end=now, complete=reason is None)
    if reason:
        episode["reason"] = reason
    return episode


def retain(history, episode):
    # Keep useful controls/boosts independently of a run of interrupted attempts.
    def key(item):
        return item["context"]["zone"], item["kind"], item["complete"]
    peers = [item for item in history if key(item) == key(episode)]
    limit = PER_ROOM_KIND if episode["complete"] else 1
    remove = {id(item) for item in peers[:max(0, len(peers) + 1 - limit)]}
    return [item for item in history if id(item) not in remove] + [episode]


def sanitize_journal(data, rooms):
    """Auxiliary data must never invalidate a usable command/return journal."""
    def number(x):
        return type(x) in (int, float) and -1e15 < x < 1e15

    def valid(item):
        if not isinstance(item, dict) or item.get("kind") not in ("native", "boost"):
            return False
        c = item.get("context")
        if (not isinstance(c, dict) or not isinstance(c.get("zone"), str) or c["zone"] not in rooms
            or not all(isinstance(c.get(k), str) for k in ("slot","trigger","gains","source","regime"))
            or not all(number(c.get(k)) for k in ("goal","temp","slope","outside","supply"))
            or not number(item.get("start"))):
            return False
        points = item.get("samples")
        return (isinstance(points, list) and 0 < len(points) <= 180
                and all(isinstance(p,list) and len(p)==2 and all(number(x) for x in p) for p in points)
                and all(a[0]<b[0] for a,b in zip(points,points[1:])))

    dirty = False
    if "boost_episodes" in data:
        raw = data["boost_episodes"]
        history = []
        if isinstance(raw, list):
            for item in raw:
                if valid(item) and type(item.get("complete")) is bool and number(item.get("end")):
                    history = retain(history, item)
        dirty = history != raw
        data["boost_episodes"] = history
    if "boost_observations" in data:
        raw = data["boost_observations"]
        dirty = dirty or raw != {}
        # No process restart can attest what happened to any in-flight curve.
        # Close it at the last witnessed reading, before any use of its HA IDs.
        if isinstance(raw, dict):
            for zone, item in raw.items():
                if valid(item) and item["context"]["zone"] == zone:
                    data["boost_episodes"] = retain(data.get("boost_episodes", []),
                        finished(item, item["samples"][-1][0], "redemarrage_observation_interrompue"))
        data["boost_observations"] = {}
    order = data.get("order")
    if isinstance(order, dict):
        # A newly started process cannot have witnessed the dispatch.
        dirty = dirty or "boost_observation_seed" in order
        order.pop("boost_observation_seed", None)
    return dirty


class Observer:
    def __init__(self):
        self.recent = {}
        self.origins = {}
        self.first_poll = True

    def context(self, sample):
        if not sample:
            return None
        recent = self.recent.get(sample["context"]["zone"], ())
        for point in reversed(recent):
            delta = sample["at"] - point["at"]
            if (ANCHOR_WINDOW <= delta <= MAX_GAP and point["continuity"] == sample["continuity"]
                and point["context"]["gains"] == sample["context"]["gains"]):
                return {**sample["context"], "slope": (sample["context"]["temp"] -
                        point["context"]["temp"]) * 1800 / delta}
        return None

    @staticmethod
    def trigger(previous, frame):
        if (not previous or not frame["comfort"] or not frame["needs_heat"]
            or previous["continuity"] != frame["continuity"]):
            return None
        if (not previous["comfort"] and previous["context"]["goal"] < frame["context"]["goal"]
            and previous["at"] < frame["slot_start"] <= frame["at"]):
            return "reprise_programme"
        if (previous["comfort"] and not previous["needs_heat"] and same_conditions(previous, frame)):
            return "reprise_demande"
        return None

    def may_start(self, frame):
        if not frame:
            return False
        previous = self.recent.get(frame["context"]["zone"])
        return bool(previous and 0 <= frame["at"] - previous[-1]["at"] <= MAX_GAP
                    and all(t > old for t, old in zip(frame["reports"], previous[-1]["reports"]))
                    and self.trigger(previous[-1], frame) and self.context(frame))

    def context_for_policy(self, frame, data, now):
        if not frame or not frame["needs_heat"]:
            return None
        room = frame["context"]["zone"]
        points = self.recent.get(room)
        if not points or not 0 <= frame["at"] - points[-1]["at"] <= MAX_GAP:
            return None
        origin = self.origins.get(room)
        if origin and same_conditions(origin, frame):
            return origin["context"]
        if not all(t > old for t, old in zip(frame["reports"], points[-1]["reports"])):
            return None
        trigger = self.trigger(points[-1], frame)
        context = self.context(frame)
        return {**context, "trigger":trigger} if trigger and context else None

    def observe(self, data, frames, now, native_allowed):
        active = dict(data.get("boost_observations", {}))
        history = data.get("boost_episodes", [])
        closed = []
        restarted = self.first_poll
        self.first_poll = False
        for room, frame in frames.items():
            track = active.get(room)
            context = self.context(frame)
            previous = self.recent.get(room)
            prior = previous[-1] if previous else None
            if (not frame or not prior or prior["continuity"] != frame["continuity"]
                or not 0 <= frame["at"] - prior["at"] <= MAX_GAP
                or any(t < old for t, old in zip(frame["reports"], prior["reports"]))):
                previous = self.recent[room] = deque(maxlen=64)
                prior = None
                context = None
                self.origins.pop(room, None)
            if frame and (not frame["needs_heat"] or
                          (room in self.origins and not same_conditions(self.origins[room], frame))):
                self.origins.pop(room, None)
            distinct = bool(frame and (not prior or
                            all(t > old for t, old in zip(frame["reports"], prior["reports"]))))
            if distinct:
                previous.append(frame)
                while len(previous) > 1 and frame["at"] - previous[0]["at"] > MAX_GAP:
                    previous.popleft()
            if track:
                reason = None
                if restarted:
                    reason = "redemarrage_observation_interrompue"
                elif not frame or not same_conditions(track, frame):
                    reason = "conditions_ou_programme_modifies"
                elif (now - track["samples"][-1][0] > MAX_GAP
                      or any(t < old for t, old in zip(frame["reports"], track["reports"]))):
                    reason = "rupture_des_rapports"
                if reason:
                    closed.append(finished(active.pop(room), now, reason))
                    continue
                if not all(t > old for t, old in zip(frame["reports"], track["reports"])):
                    continue
                samples = track["samples"]
                if frame["at"] - samples[-1][0] < 60:
                    continue
                active[room] = track = {**track, "reports": frame["reports"],
                                       "samples": samples + [[frame["at"], frame["context"]["temp"]]]}
                returned = track.get("returned_at")
                # A native control must also cover the short dispatch/confirmation
                # latency between demand onset and the actual start of a boost.
                margin = 10 * 60 if track["kind"] == "native" else 0
                if returned is not None and frame["at"] >= returned + POST_SECONDS + margin:
                    closed.append(finished(active.pop(room), frame["at"]))
                continue
            if not (room in native_allowed and frame and distinct and prior and context):
                continue
            # One rising edge of unmet demand, shared by exposed and native arms.
            trigger = self.trigger(prior, frame)
            if trigger:
                context["trigger"] = trigger
                self.origins[room] = {**frame, "context": context}
                active[room] = {"kind": "native", "start": frame["at"], "returned_at": frame["at"] + 1200,
                                "planned_minutes": 20, "context": context, "guard": frame["guard"],
                                "reports": frame["reports"], "confirmed": False,
                                "samples": [[frame["at"], frame["context"]["temp"]]]}
        for episode in closed:
            history = retain(history, episode)
        changes = {}
        if active != data.get("boost_observations", {}):
            changes["boost_observations"] = active
        if closed:
            changes["boost_episodes"] = history
        return changes, closed

    def seed_for_order(self, data, zone, frame, now):
        track = data.get("boost_observations", {}).get(zone)
        if (not track or track["kind"] != "native" or not frame or not frame["needs_heat"]
            or not 0 <= now - track["start"] <= ANCHOR_WINDOW or not same_conditions(track, frame)):
            return None
        return track


def on_dispatch(data, order, now):
    """Any new excursion interrupts native controls and passive carry-over windows."""
    active = data.get("boost_observations", {})
    if not active:
        return {}
    history = data.get("boost_episodes", [])
    for track in active.values():
        if track != order.get("boost_observation_seed"):
            history = retain(history, finished(track, now, "autre_commande"))
    changes = {"boost_observations": {}}
    if history is not data.get("boost_episodes") and history:
        changes["boost_episodes"] = history
    return changes


def on_confirmation(order, receipt, sent_at, now):
    seed = order.get("boost_observation_seed")
    if seed is None or not 0 <= now - seed["start"] <= ANCHOR_WINDOW:
        return {}
    track = {**seed, "kind": "boost", "confirmed": True, "returned_at": None,
             "sent_at": sent_at, "confirmed_at": now, "owned": receipt,
             "planned_minutes": (order.get("boost_policy") or {}).get("minutes", 20)}
    return {"boost_observations": {order["zone"]: track}}


def on_return(data, zone, now, confirmed):
    active = data.get("boost_observations", {})
    track = active.get(zone)
    if not track or track["kind"] != "boost":
        return {}
    if confirmed:
        return {"boost_observations": {**active, zone: {**track, "returned_at": now,
                                                       "owned": data["receipt"]}}}
    return {"boost_observations": {k:v for k,v in active.items() if k != zone},
            "boost_episodes": retain(data.get("boost_episodes", []),
                                     finished(track, now, "retour_non_attribue"))}
