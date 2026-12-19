"""One isolated A/B experiment on two abstract simulator levels. No bus mapping."""
from statistics import mean

import house_control as h
import circuit_c


class PumpReplay:
    def __init__(self):
        self.before = []
        self.after = []
        self.last = None
        self.commands = []

    def observe(self, house, rows, now, level):
        saved = house.data.get("pump_experiment", {})
        phase = saved.get("phase", "baseline")
        if phase in ("closed", "uncertain"):
            return saved
        if phase == "returning":
            if level == "base" and 0 < now-saved["at"] <= 90:
                return dict(saved, phase="closed", confirmed_at=now)
            return dict(saved, phase="uncertain", reason="retour_non_confirme")
        active = phase == "trial"

        def stop(reason, result="non_concluant", **metrics):
            self.before.clear()
            if not active:
                return dict(phase="baseline", reason=reason)
            record = dict(at=now, reason=reason, result=result, **metrics)
            if level != "lower" or not 0 < now-saved["at"] <= 90:
                return dict(record, phase="uncertain")
            self.commands.append((now, "base"))
            return dict(record, phase="returning")

        if level != ("lower" if active else "base"):
            return stop("niveau_non_confirme")
        if active and not self.before:
            return stop("interruption_du_rejeu")
        history = house.circuit_history
        hyd = house.last["hydraulic"]
        proof = h.read_proof(rows, now)
        if (not house.authorized or house.data["phase"] != "idle" or house.protected
                or house.stop_c or house.wilo_hydraulic_pending or house.unresolved_incidents() or house.last.get("order")
                or not history or history[-1][0] != now or not proof or not hyd["valid"]
                or house.flow_ready is None or house.wilo_recovery_pending
                or hyd["watts"] is None or not 0 < hyd["watts"] < 1000
                or not 0 < hyd["delta"] <= 15):
            return stop("conditions_non_confirmees")
        _, key, outside, rooms, stamp, target, supply = history[-1]
        if (key[0] != 23 or key[-1] or not rooms or key[3]["regime"] != "day"
                or any(not r["vote"] for r in rooms.values())):
            return stop("couverture_insuffisante")
        if proof.value < (circuit_c.MIN_FLOW if active else 2.):
            return stop("debit_insuffisant", "defavorable")
        if any(r["gap"] > (0 if active else -.2) for r in rooms.values()):
            return stop("marge_de_confort_perdue", "defavorable")
        point = (now, proof.sequence, proof.acquired_at, hyd["life"], stamp)
        if self.before:
            base = self.before[0]
            if (not 0 < now-self.last[0] <= 90 or not all(a>b for a,b in zip(point,self.last))
                    or proof.session != base["session"] or key != base["key"]
                    or abs(outside-base["outside"]) > .5 or abs(supply-base["supply"]) > 2
                    or abs(target-base["target"]) > 1):
                return stop("mesures_ou_contexte_non_comparables")
        self.last = point
        window = self.after if active else self.before
        window.append(dict(at=now, watts=hyd["watts"], key=key, outside=outside,
                           supply=supply, target=target, session=proof.session,
                           reports={e:r["reported"] for e,r in rooms.items()}))
        elapsed = now-window[0]["at"]
        if elapsed < (2700 if active else 1800):
            return dict(phase=phase, at=now, observed_s=elapsed)
        if any(r["reported"] <= window[0]["reports"][e] for e,r in rooms.items()):
            return stop("rapports_des_pieces_non_renouveles")
        if not active:
            self.commands.append((now, "lower"))
            return dict(phase="trial", at=now, reason="marge_collective_et_debit_stables")
        def average(samples):
            return sum(mean((a["watts"], b["watts"]))*(b["at"]-a["at"])
                       for a,b in zip(samples,samples[1:]))/(samples[-1]["at"]-samples[0]["at"])
        left, right = average(self.before), average(self.after)
        better = right <= left*.95
        return stop("puissance_reduite" if better else "gain_insuffisant",
                    "favorable" if better else "non_concluant",
                    watts_before=left, watts_after=right)
