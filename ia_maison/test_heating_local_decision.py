"""Local checkout integration and synthetic evidence boundaries for the dashboard."""
import unittest

import circuit_c
import heating_history
import heating_journal
import heating_local_decision as local
import test_circuit_ambient_main as simulation


T = 1730000000
DAY = circuit_c.DAY


def observation(at=T, captured=T+2):
    return {"at": captured, "cycle_started_at": at, "rooms": [], "samples": [], "decision": None}


def marked(at, reason, *, zone=DAY):
    return {"at": at, "zone": zone, "before": 23., "want": 22.5, "event": reason}


def fill(event, report, data, *, enabled=True):
    local.enrich(event, report, data, enabled=enabled, adaptive_enabled=True)
    return event


def view(events, at=T+10):
    return heating_journal.project({"schema_version": 1, "events": events}, mode="local", as_of=at)


class LocalHeatingDecision(unittest.TestCase):
    def test_confirmed_step_and_return_timestamps_from_ledger_only(self):
        for reason, phase, dispatch, endpoint in (
            ("palier_circuit_confirme_modbus", "active", "intention_palier_circuit", 22.5),
            ("repli_circuit_confirme", "idle", "confort_degrade", 23.),
        ):
            with self.subTest(reason=reason):
                event = fill(observation(), {}, {"phase": phase, "sent_at": T-50,
                      "events": [marked(T-50, dispatch), marked(T+1, reason)]})
                self.assertEqual(event["decision"]["at"], T+1)
                self.assertEqual(event["decision"]["attribution"], "confirmed")
                self.assertEqual(event["confirmation"]["target_c"], endpoint)
                self.assertEqual(event["confirmation"]["command_at"], T-50)
                during = view([event], T+1)
                self.assertEqual(during["timeline"], [])
                after = view([event])
                self.assertEqual(after["timeline"][-1]["at"], after["decision"]["at"])
                self.assertNotEqual(after["decision"]["at"], after["as_of"])

    def test_stale_future_or_other_zone_event_is_not_an_acknowledgement(self):
        raw = {"phase": "active", "order": {"adaptive_c": True}, "sent_at": T-55, "events": [
            marked(T-1, "palier_circuit_confirme_modbus"), marked(T+1, "repli_circuit_confirme", zone="climate.room"),
            marked(T+3, "repli_circuit_confirme")]}
        event = fill(observation(), {"adaptive_circuit": {"reason": "consigne_externe_ou_preuve_circuit_perdue"}}, raw)
        self.assertIsNone(event["decision"])
        self.assertNotIn("confirmation", event)

    def test_unmatched_prior_intention_never_yields_detailed_receipt(self):
        event = fill(observation(), {}, {"phase": "active", "sent_at": T-50, "events": [
               marked(T-50, "intention_palier_circuit", zone="climate.room"), marked(T, "palier_circuit_confirme_modbus")]})
        self.assertEqual(event["decision"]["action"], "confirmed")
        self.assertNotIn("confirmation", event)

    def test_proposal_does_not_turn_measured_room_temperature_into_ack(self):
        event = observation()
        event["samples"] = [{"id": "room_temperature", "value": 22.5, "unit": "°C", "origin": "measured", "at": T}]
        fill(event, {"adaptive_circuit": {"reason": "confort_stable_a_la_cible"},
                     "order": {"adaptive_c": True, "want": 22.5}}, {"phase": "idle"})
        self.assertEqual((event["decision"]["action"], event["decision"]["attribution"]), ("propose", "unknown"))
        self.assertIsNone(event["decision"]["observed_setting"])
        self.assertNotIn("confirmation", event)

    def test_disabled_local_and_priority_veto_keep_distinct_reasons(self):
        report = {"adaptive_circuit": {"reason": "correction_locale_prioritaire_eau_disponible"},
                  "order": {"eid": "climate.room"}, "dispatch_blocker": "historique_danfoss_non_probant"}
        result = fill(observation(), report, {"phase": "idle"})["decision"]
        self.assertEqual(result["first_veto"], "correction_locale_prioritaire_eau_disponible")
        self.assertIsNotNone(result["alternative"])
        self.assertIsNone(result["resume_condition"])
        disabled = fill(observation(), report, {}, enabled=False)
        self.assertEqual(disabled["decision"]["action"], "observe")
        self.assertNotIn("confirmation", disabled)

    def test_current_recheck_uses_first_guard_even_if_earlier_plan_was_favourable(self):
        event = observation()
        event["rooms"] = [{"room": "room_05", "reference_room": True}]
        fill(event, {"order": {"adaptive_c": True, "want": 22.5}, "dispatch_blocker": "decision_circuit_modifiee_a_la_relecture",
                     "adaptive_circuit": {"reason": "confort_stable_a_la_cible",
                                          "recheck": {"reason": "deficit_source_ambiante_interdit_la_baisse"}}}, {})
        self.assertEqual(event["decision"]["first_veto"], "deficit_source_ambiante_interdit_la_baisse")
        self.assertEqual(event["decision"]["room"], "room_05")
        self.assertIsNotNone(event["decision"]["resume_condition"])
        self.assertNotIn("confirmation", event)

    def test_only_explicit_timestamped_missing_samples_break_curve(self):
        event = {"at": T+5, "samples": [
            {"id": "room_head_temperature", "value": 20, "unit": "°C", "at": T, "source": "thermostat_group",
             "origin": "measured"}, {"id": "room_head_temperature", "unit": "°C", "value": None, "at": T+1},
            {"id": "room_head_temperature", "value": None, "unit": "°C"},
            {"id": "room_head_temperature", "value": None, "unit": "°C", "at": T+8}]}
        curve = view([event])["curves"][0]
        self.assertEqual([heating_journal.timestamp(at) for at in curve["gaps"]], [T+1])
        self.assertEqual(curve["points"][0]["source"], "thermostat_group")

    def test_room_report_time_and_origin_stay_distinct_from_target_and_head(self):
        def sensor(value, source, at, unit="°C"):
            return {"value": value, "unit": unit, "origin": "measured", "at": at,
                    "source": source, "clock": "last_reported"}
        room = {"room": "A", "temperature": sensor(20, "room_probe", T-30),
                "head_temperature": sensor(19, "thermostatic_head", T-9),
                "target": sensor(21, "thermostatic_head", T-8), "demand": sensor(1, "thermostatic_head", T-7, "0/1")}
        event = {"at": T, "rooms": [room]}
        result = view([event], T+10)["rooms"][0]
        self.assertEqual((result["source_age_s"], result["temperature"]["source"], result["temperature"]["clock"]),
                         (40, "room_probe", "last_reported"))
        self.assertEqual((result["temperature"]["value"], result["head_temperature"]["value"],
                          result["target"]["value"], result["demand"]["value"]), (20, 19, 21, 1))
        room["temperature"] = None
        missing = view([event], T+10)["rooms"][0]
        self.assertIsNone(missing["temperature"]["value"])
        self.assertIsNone(missing["source_age_s"])

    def test_app_main_cold_after_exposes_both_hardware_confirmations_once(self):
        bench = simulation.CircuitAmbientMainTest()
        self.addCleanup(bench.doCleanups)
        bench.setUp()
        bench.replay("cold_after")
        journal = heating_history.local_events(bench.root/"heating_journal_v3.sqlite3")
        out = heating_journal.project(journal, mode="local", as_of=bench.now)
        receipts = [(r["reason"], r["confirmation"]["kind"], r["confirmation"]["target_c"])
                    for r in out["timeline"] if "confirmation" in r]
        self.assertEqual(receipts, [("palier_circuit_confirme_modbus", "step", 22.5),
                                    ("repli_circuit_confirme", "return", 23.)])
