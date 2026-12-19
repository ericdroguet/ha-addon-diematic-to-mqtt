"""One offline proposal per poll. Hydraulic evidence never authorizes a pump write."""
import circuit_c
import house_control as h


class Coordination:
    def __init__(self):
        self.low = []

    def choose(self, controller, rows, report, now, record):
        order = report.get("order") or {}
        hyd = report["hydraulic"]
        cold = [eid for eid, z in report["zones"].items()
                if z["gap"] >= .45 and z["action"] == "heating"]
        water = report.get("circuit")
        proof = h.read_proof(rows, now)
        low = (water and hyd["valid"] and proof and proof.value < circuit_c.MIN_FLOW
               and (proof.value <= .15 or (len(cold) >= 3 and hyd["delta"] >= 5)))
        if record:
            if not low:
                self.low.clear()
            else:
                point = (proof.session, proof.sequence, proof.acquired_at, hyd["life"])
                if self.low:
                    last = self.low[-1]
                    if (last[0] != point[0] or point[1] < last[1] or point[3] < last[3]
                            or not 0 <= point[2] - last[2] <= 150):
                        self.low.clear()
                if not self.low or all(a > b for a,b in zip(point[1:], self.low[-1][1:])):
                    self.low.append(point)
                    self.low = self.low[-3:]

        def choice(lever, reason, allow=False):
            return dict(lever=lever, reason=reason, allow=allow, demand_rooms=cold,
                        flow=proof.value if proof else None, low_samples=len(self.low),
                        room=order.get("eid") if lever == "danfoss" else None,
                        target=order.get("want") if allow else None)

        # Existing sessions are reconciled by the coordinator, including
        # manual changes, outstanding confirmations and owned reversals.
        if controller.data.get("phase") != "idle":
            return choice("follow_up", "verification_action_en_cours")
        if order.get("energy_return"):
            return choice("circuit_c", report["reason"], True)
        if not controller.authorized:
            return choice("hold", "simulation_desactivee")
        if not water:
            return choice("hold", report["reason"])
        if not hyd["valid"] or not proof:
            return choice("hold", "preuve_hydraulique_incomplete")
        if low:
            if len(self.low) == 3 and self.low[-1][2]-self.low[0][2] >= 90:
                return choice("diagnostic_wilo", "debit_faible_persistant_verifier_distribution")
            return choice("hold", "debit_faible_a_confirmer")
        if (controller.flow_ready is None or controller.wilo_recovery_pending
                or proof.value < circuit_c.MIN_FLOW):
            return choice("hold", "requalification_hydraulique_requise")
        if order.get("eid") in h.DANFOSS:
            qualified = controller.flow_ready
            if (controller.wilo_advanced_at is None or not 0 <= now-controller.wilo_advanced_at <= 240
                    or hyd["life"] < controller.wilo_life
                    or proof.session != qualified.session
                    or (proof != qualified and (proof.sequence <= qualified.sequence
                                                or proof.acquired_at <= qualified.acquired_at))):
                return choice("hold", "continuite_wilo_non_confirmee")
            eid = order["eid"]
            room = rows[eid]
            if (controller.unresolved_incidents() or h.a(room).get("restored")
                    or (room.get("context") or {}).get("user_id")
                    or h.a(room).get("temperature_unit", "°C") != "°C"
                    or order["want"] != round(order["before"] + .5, 1)
                    or order["want"] > 24):
                return choice("hold", "correction_locale_non_autorisee")
            return choice("danfoss", report["reason"], True)
        if order.get("eid") == h.DAY:
            return choice("circuit_c", report["reason"], True)
        if len(cold) >= 3 and water["supply"] < 43:
            return choice("diagnostic_c", "deficit_collectif_depart_bas_verifier_marge_c")
        if len(cold) == 1 and water["supply"] < 43:
            return choice("hold", "eau_insuffisante_pour_correction_locale")
        return choice("hold", (report.get("adaptive_circuit") or {}).get("reason", report["reason"]))
