"""Local checkout integration and synthetic evidence boundaries for the dashboard."""
import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import circuit_c
import heating_dashboard_http
import heating_dashboard_ui
import heating_history
import heating_journal
import heating_local_decision as local
import heating_observations
import house_control
import pilot
import test_circuit_ambient_main as simulation
import test_house_control as house_simulation
import test_pilot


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
    def test_incident_survives_parallel_decisions_then_disappears_without_a_fake_receipt(self):
        zone = "climate.chambre_monique"
        incident = dict(opened_at=T, initial_setpoint=19, requested_setpoint=19.5, observed_setpoint=19.5,
                        recorder_reason="changement_thermostat_non_thermique", command={"secret": "private-token"})
        data = {"phase": "idle", "danfoss_incidents": {zone: incident},
                "events": [dict(marked(T, "quarantaine_danfoss", zone=zone), before=19, want=19.5,
                                decision_note="Chambre 10 sous la cible.")]}
        report = {"adaptive_circuit": {"reason": "demande_c_stable"}}
        first = fill(observation(), report, data)
        next_poll = fill(observation(T+30, T+31), report, data)
        incident.update(resolved_at=T+59)
        resolved = fill(observation(T+60, T+61), report, data)
        with TemporaryDirectory() as folder:
            path = Path(folder)
            for event in (first, next_poll, resolved):
                heating_history.record(path / "heating_journal_v3.sqlite3", event)
            def read(url, at):
                status, body, _ = heating_dashboard_http.get_journal(url, path, at)
                self.assertEqual(status, 200)
                return body.decode()
            raw = read("/api/v3/heating-journal", T+31)
            for secret in ("Monique", "private-token", zone):
                self.assertNotIn(secret, raw)
            parsed = json.loads(raw)
            self.assertEqual(parsed["decision"]["action"], "hold")
            self.assertEqual(parsed["open_returns"][0]["room"], "Chambre 10")
            self.assertNotIn("confirmation", parsed["timeline"][0])
            self.assertNotIn("target_c", parsed["timeline"][0])
            ongoing = read("/chauffage", T+31).replace("\xa0", " ")
            summary = ongoing.split("<details", 1)[0]
            self.assertIn("Maintien de la consigne", summary)
            self.assertIn("Chambre Monique · Retour Danfoss non confirmé", summary)
            self.assertIn("Lue à l’ouverture 19,5 °C", summary)
            self.assertIn("Demandée 19,5 °C", summary)
            self.assertIn("Initiale 19 °C", summary)
            self.assertIn("changement d’état du thermostat", summary)
            self.assertNotIn("Chambre 10", ongoing)
            latest = read("/chauffage", T+61)
            self.assertNotIn("Retour Danfoss non confirmé", latest.split("<details", 1)[0])
            self.assertIn("Retour Danfoss non confirmé", latest.split('id="journal"', 1)[1])
            self.assertNotIn("Restitution confirmée", latest)

    def test_private_aliases_only_resolve_in_local_html_including_old_decisions(self):
        snapshot = {"mode": "local", "decision": {"explanation": "À vérifier · Chambre 10"},
                    "rooms": [{"room": "room_07", "label": "Chambre 07"}, {"room": "room_11", "label": "Salle de bains"}],
                    "timeline": [{"room": "Chambre 08", "local": True, "action": "observe"}]}
        original = copy.deepcopy(snapshot)
        local_page = heating_dashboard_ui.page(snapshot).decode()
        self.assertEqual(snapshot, original)
        replay = heating_dashboard_ui.page(dict(snapshot, mode="replay")).decode()
        for label in ("Chambre Monique", "Chambre Adaline", "Chambre Octave", "Salle de bains Valéric"):
            self.assertIn(label, local_page)
            self.assertNotIn(label, replay)
        self.assertIn("À vérifier · Chambre 10", replay)

    def test_malformed_future_unknown_and_resolved_incidents_are_not_exported(self):
        incidents = {"climate.chambre_monique": {"opened_at": T+100, "initial_setpoint": 18},
                     "climate.sdb_valeric": {"opened_at": T-60, "resolved_at": T-1},
                     "climate.chambre_octave": "private-token",
                     "climate.unknown": {"opened_at": T, "requested_setpoint": 19}}
        self.assertNotIn("open_returns", fill(observation(), {}, {"danfoss_incidents": incidents}))

    def test_change_in_room_to_check_is_not_hidden_by_identical_veto(self):
        def capture(offset, label):
            report = {"adaptive_circuit": {"reason": "couverture_des_pieces_incomplete",
                                           "decision_note": "À vérifier · " + label}}
            return fill(observation(T+offset, T+offset+1), report, {"phase": "idle"})

        with TemporaryDirectory() as folder:
            path = Path(folder) / "heating.sqlite3"
            for offset, label in ((0, "Chambre 10"), (30, "Cuisine"), (60, "Cuisine")):
                heating_history.record(path, capture(offset, label))
            result = view(heating_history.local_events(path)["events"], T+65)
        self.assertEqual(len(result["timeline"]), 2)
        self.assertEqual(result["decision"]["explanation"], "À vérifier · Cuisine")

    def adaptive_bench(self):
        bench = test_pilot.Range()
        self.addCleanup(bench.doCleanups)
        with patch.object(pilot, "ContinuousPilot", pilot.AdaptivePilot):
            bench.setUp()
        database = bench.path.parent / "heating.sqlite3"

        def capture(minute):
            bench.tick(minute)
            house, at = bench.house, bench.last_tick
            self.assertIsNone(house.error)
            event = heating_observations.capture(bench.rows, house.last, house.data, at+1,
                      house=house_control, ambient_enabled=True, salon_icon_mode=house.salon_icon_mode,
                      valeric_danfoss=house.valeric_danfoss)
            event["cycle_started_at"] = at
            heating_history.record(database, fill(event, house.last, house.data))
            return heating_journal.project(heating_history.local_events(database), mode="local", as_of=at+1)

        return bench, capture

    def test_adaptive_trend_explanation_counts_down_in_saved_journal_before_circuit_receipt(self):
        bench, capture = self.adaptive_bench()
        bench.backend.write = Mock(side_effect=AssertionError("unexpected local command"))
        for minute in range(15):
            snapshot = capture(minute)
            row = snapshot["decision"]
            status = bench.house.last["adaptive_circuit"]
            self.assertEqual((row["action"], row["reason"]), ("observe", "confirmation_tendance_c"))
            self.assertIn(f"{15-minute} min", row["explanation"])
            self.assertIn("Cuisine", row["explanation"])
            self.assertIn("Séjour", row["explanation"])
            self.assertTrue(row["alternative"])
            self.assertEqual(row["alternative"], status["alternative"])
            self.assertEqual(snapshot["timeline"][-1]["explanation"], status["decision_note"])
            self.assertFalse(bench.actions)
        intent = capture(15)["timeline"][-1]
        self.assertEqual(intent["action"], "apply")
        self.assertEqual(intent["reason"], "confirmation_commande_attendue")
        self.assertNotIn("confirmation", intent)
        bench.apply_command()
        confirmed = capture(16)["timeline"][-1]
        self.assertEqual(confirmed["confirmation"]["target_c"], 22.5)
        self.assertEqual(confirmed["explanation"], intent["explanation"])
        self.assertEqual(capture(17)["timeline"][-1], confirmed)
        bench.backend.write.assert_not_called()

    def test_adaptive_local_setpoint_and_explanation_survive_active_phase(self):
        bench, capture = self.adaptive_bench()
        zone = "climate.cuisine_2"
        bench.rows[zone]["attributes"].update(current_temperature=20.6, hvac_action="heating")

        def write(eid, target, baseline):
            row = bench.rows[eid]
            row["attributes"]["temperature"] = target
            row["context"] = {"id": "test-command"}
            row["last_updated"] = test_pilot.iso(bench.last_tick)
            return {eid: "test-command"}

        bench.backend.write = Mock(side_effect=write)
        bench.backend.read_confirmation = Mock(return_value=bench.rows)
        capture(0)
        step = capture(1)
        active = capture(2)
        self.assertEqual(step["decision"]["action"], "confirmed")
        self.assertEqual(active["timeline"], step["timeline"])
        self.assertEqual(active["decision"]["reason"], "correction_locale_en_cours")
        for row in (step["timeline"][-1], active["decision"]):
            self.assertEqual((row["room"], row["before_c"], row["target_c"]), ("Cuisine", 21.5, 22.))
            self.assertIn("20,6 °C", row["explanation"])
            self.assertIn("circuit C", row["alternative"])
        self.assertEqual(active["decision"]["observed_setting"]["value"], 23.)
        self.assertFalse(bench.actions)
        bench.backend.write.assert_called_once_with(zone, 22., 21.5)

    def test_real_coordinator_fast_danfoss_confirmation_and_return_in_one_poll_each(self):
        bench = house_simulation.RESTCycleTest()
        self.addCleanup(bench.doCleanups)
        bench.setUp()
        bench.fast_read = bench.acknowledged_snapshot
        events = []

        def capture(elapsed):
            bench.tick(elapsed)
            event = observation(bench.now, bench.now + 1)
            event["samples"].append({"id": "circuit_setting", "at": bench.now,
                                      "value": 23, "unit": "°C", "origin": "measured"})
            events.append(fill(event, bench.controller.last, bench.controller.data))
            return view(events, bench.now + 1)

        capture(0)
        confirmed = capture(60)
        self.assertEqual(confirmed["decision"]["room"], "Salon TV")
        self.assertEqual(confirmed["decision"]["action"], "confirmed")
        self.assertTrue(confirmed["decision"]["local"])
        self.assertEqual(confirmed["decision"]["observed_setting"]["value"], 23)
        self.assertIsNone(confirmed["decision"]["candidate_setting"]["value"])
        self.assertNotIn("confirmation", view(events, bench.now)["timeline"][-1])
        bench.history = [copy.deepcopy(bench.rows[bench.eid]), copy.deepcopy(bench.pending)]
        bench.rows[bench.eid] = bench.pending
        bench.ambient_report(66)
        active = capture(120)
        self.assertEqual(active["decision"]["reason"], "correction_locale_en_cours")
        self.assertEqual(active["timeline"], confirmed["timeline"])
        done = capture(1200)
        self.assertEqual(bench.actions, [22., 21.5])
        receipts = [row for row in done["timeline"] if "confirmation" in row]
        self.assertEqual([(r["action"], r["before_c"], r["target_c"]) for r in receipts],
                         [("confirmed", 21.5, 22.), ("restored", 22., 21.5)])
        self.assertEqual(receipts[-1]["confirmation"]["kind"], "return")
        self.assertEqual(receipts[-1]["start_temp"], 20.4)
        self.assertIn("end_temp", receipts[-1])
        self.assertIn("evaluation", receipts[-1])
        self.assertNotIn(bench.eid, json.dumps(done))
        self.assertNotIn("synthetic-ha-", json.dumps(done))

    def test_danfoss_proposal_send_and_uncertainty_are_not_confirmations(self):
        zone = "climate.cuisine_2"
        order = {"zone": zone, "eid": zone, "before": 21.5, "want": 22, "decision_note": "Cuisine sous sa cible.",
                 "alternative": "Garder le circuit C à sa consigne."}
        report = {"order": order, "adaptive_circuit": {"reason": "demande_c_stable", "decision_note": "Autre motif."}}
        data = {"phase": "pending", "sent_at": T, "order": order,
                "events": [dict(order, event="intention_commande", at=T)]}
        for state, expected in (({"phase": "idle"}, "propose"), (data, "propose"),
                                (dict(data, receipt={zone: "synthetic-context"}), "apply"),
                                (dict(data, receipt={"climate.sejour": "another-context"}), "propose"),
                                (dict(data, danfoss_dispatch="envoi_possible_resultat_perdu"), "veto")):
            row, = view([fill(observation(), report, state)])["timeline"]
            self.assertEqual((row["action"], row["room"]), (expected, "Cuisine"))
            self.assertNotIn("confirmation", row)
            if expected != "veto":
                self.assertEqual(row["explanation"], order["decision_note"])
                self.assertEqual(row["alternative"], order["alternative"])

    def test_publication_requires_matching_identifier_and_is_not_confirmation(self):
        for published, expected in ((None,"propose"),("old","propose"),("current","apply")):
            state = {"phase":"pending", "sent_at":T, "circuit_command":"current",
                     "circuit_published":published, "events":[marked(T,"intention_palier_circuit")]}
            event = fill(observation(), {}, state)
            self.assertEqual(event["decision"]["action"], expected)
            self.assertNotIn("confirmation", event)

    def test_return_and_late_danfoss_result_are_separate(self):
        row = dict(marked(T, "retour_confirme_dans_ha", zone="climate.sejour"), start_temp=20.8,
                   end_temp=21.1, evaluation="effet_non_mesurable", decision_note="Déficit initial.",
                   return_note="Fin de la correction locale.")
        initial = fill(observation(), {}, {"phase": "idle", "events": [row]})
        later = dict(row, event="effet_danfoss_observe_apres_restitution", at=T+60, evaluation="amelioration_observee")
        final = fill(observation(T+60, T+61), {}, {"phase": "idle", "events": [row, later]})
        early = view([initial, final])["decision"]
        self.assertEqual(early["explanation"], row["return_note"])
        self.assertEqual(early["evaluation"], "effet_non_mesurable")
        after = view([initial, final], T+62)["timeline"][-1]
        self.assertEqual((after["action"], after["evaluation"]), ("observe", "amelioration_observee"))
        self.assertNotIn("target_c", after)
        self.assertNotIn("confirmation", after)

    def test_stable_trend_wait_and_retry_are_explained_without_a_veto(self):
        for reason, action in (("confirmation_tendance_c", "observe"), ("demande_c_stable", "hold"),
                               ("pause_avant_nouvel_essai", "hold")):
            source = {"at": T, "reason": reason, "decision_note": "Marge insuffisante pour abaisser la consigne.",
                      "alternative": "Conserver la consigne actuelle.", "retry_after": T+900}
            for name in ("adaptive_circuit", "circuit_decision_trace"):
                result = view([fill(observation(), {name: source}, {"phase": "idle"})])
                self.assertIsNone(result["decision"]["first_veto"])
                for row in (result["decision"], result["timeline"][0]):
                    self.assertEqual((row["action"], row["explanation"]), (action, source["decision_note"]))
                    self.assertEqual(row["alternative"], source["alternative"])
                    self.assertTrue(row["retry_after"].endswith("Z"))
                    self.assertEqual(heating_journal.timestamp(row["retry_after"]), T+900)

    def test_active_circuit_and_return_preserve_order_evidence_over_next_candidate(self):
        order = dict(marked(T-90, "intention_palier_circuit"), adaptive_c=True,
                     decision_note="Marge de confort suffisante.")
        report = {"adaptive_circuit": {"reason": "demande_c_stable", "decision_note": "Autre hypothèse."}}
        event = fill(observation(), report, {"phase": "active", "sent_at": T-90, "order": order})
        self.assertEqual(event["decision"]["explanation"], order["decision_note"])
        self.assertEqual(view([event])["timeline"], [])
        mark = dict(order, event="repli_circuit_confirme", at=T+1, return_note="Le séjour se refroidit.")
        data = {"phase": "idle", "events": [mark], "circuit_c": {"day": {"retry_after": T+1800}}}
        event = fill(observation(), report, data)
        item, = view([event])["timeline"]
        self.assertEqual(item["explanation"], mark["return_note"])
        self.assertEqual((item["before_c"], item["target_c"]), (22.5, 23.))
        self.assertEqual(heating_journal.timestamp(item["retry_after"]), T+1800)
        self.assertEqual(heating_journal.timestamp(item["captured_at"]), T+2)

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
