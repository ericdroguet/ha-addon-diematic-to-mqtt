"""Regression tests for the read-only, as-of view. All inputs are invented."""
import copy
import json
import unittest

import heating_journal as journal


T = 1730000000
UNIT = "°C"


def measurement(value, unit=UNIT, origin="measured", **fields):
    return dict(value=value, unit=unit, origin=origin, confidence="medium", **fields)


def project(events, *, at=T+100, mode="replay"):
    return journal.project({"schema_version": 1, "events": events}, mode=mode, as_of=at)


class JournalContract(unittest.TestCase):
    def test_decision_fields_are_public_and_receipts_cannot_promote_a_proposal(self):
        event = {"at": T+3, "decision": {"at": T, "action": "propose", "local": True, "room": "Séjour",
                 "explanation": "Relevé de (climate.private)", "alternative": "https://private/wrong",
                 "retry_after": T-60, "start_temp": True, "end_temp": float("inf"),
                 "evaluation": "climate.private"},
                 "confirmation": {"status": "confirmed", "kind": "step", "before_c": 21.5,
                                  "target_c": 22., "command_at": T}}
        result = project([event])
        self.assertNotIn("private", json.dumps(result, allow_nan=False))
        for row in (result["decision"], result["timeline"][0]):
            self.assertTrue(row["local"])
            self.assertEqual(row["room"], "Séjour")
            self.assertIsNone(row["retry_after"])
            self.assertNotIn("confirmation", row)
            self.assertNotIn("start_temp", row)

    def test_saved_trace_explanations_are_bounded_by_capture_time(self):
        trace = {"at": T, "phase": "idle", "reason": "confirmation_tendance_c",
                 "decision_note": "La cuisine est à 22,4 °C.", "alternative": "Maintenir le circuit.",
                 "retry_after": T+900}
        data = journal.from_candidate({"circuit_decision_history": [trace]})
        self.assertFalse(journal.project(data, mode="local", as_of=T-1)["timeline"])
        row, = journal.project(data, mode="local", as_of=T)["timeline"]
        self.assertEqual(row["explanation"], trace["decision_note"])
        self.assertEqual(row["alternative"], trace["alternative"])
        self.assertEqual(journal.timestamp(row["retry_after"]), T+900)

    def test_cutoff_excludes_future_events_and_samples_within_visible_events(self):
        later = {"at": T+50, "decision": {"action": "confirmed", "reason": "resultat_plus_tard"},
                 "energy": {"measured_litres": measurement(10, "L", at=T-10)}}
        now = {"at": T, "origin": "derived", "decision": {"action": "veto", "reason": "piece_froide"},
               "samples": [{"id": "room_temperature", **measurement(30, at=T+1)},
                           {"id": "room_temperature", **measurement(17, at=T-1)}],
               "weather": {"measured_outside": measurement(99, at=T+1),
                           "estimated_outside": measurement(3, origin="estimated", at=T-60, valid_at=T+600)}}
        out = project([later, now], at=T)
        self.assertEqual(out["decision"]["action"], "veto")
        self.assertEqual(len(out["timeline"]), 1)
        self.assertEqual(out["curves"][0]["points"][0]["value"], 17)
        self.assertEqual(len(out["curves"][0]["points"]), 1)
        self.assertIsNone(out["energy"]["measured_litres"]["value"])
        self.assertIsNone(out["weather"]["measured_outside"]["value"])
        self.assertEqual(out["weather"]["estimated_outside"]["valid_at"], "2024-10-27T03:43:20Z")
        self.assertNotIn("resultat_plus_tard", json.dumps(out))
        self.assertEqual(project([later, now])["decision"]["action"], "confirmed")

    def test_empty_local_journal_is_unknown_even_if_replay_data_exists_elsewhere(self):
        empty = project([], mode="local")
        self.assertEqual((empty["mode"], empty["decision"]["action"], empty["rooms"]), ("local", "unknown", []))
        self.assertIsNone(empty["decision"]["at"])
        self.assertEqual(empty["timeline"], [])
        for metric in empty["energy"].values():
            self.assertIsNone(metric["value"])
            self.assertEqual(metric["origin"], "unknown")

    def test_version_mode_and_cutoff_require_explicit_valid_values(self):
        for version in (True, "1", 0, 2):
            with self.assertRaises(ValueError):
                journal.project({"schema_version": version, "events": []}, mode="local", as_of=T)
        for mode, at in (("automatic", T), ("replay", "2024-01-01T12:00"), ("local", float("inf")), ("local", True)):
            with self.assertRaises(ValueError):
                project([], mode=mode, at=at)
        self.assertEqual(journal.timestamp("2024-10-27T04:33:20+01:00"), T)

    def test_projection_allowlist_omits_unrelated_data_and_provenance_values(self):
        marker = "PRIVATE_UNRELATED_FIELD"
        raw = {"at": T, "note": marker, "token": marker, "decision": {"action": "hold", "owner": marker},
               "samples": [{"id": marker, **measurement(4)}, {"id": "room_temperature", "label": marker,
               **measurement(20, source=marker, clock=marker)}],
               "rooms": [{"room": "A", "uuid": marker}], "energy": {"logs": marker}, "weather": {"notes": marker}}
        original = copy.deepcopy(raw)
        out = project([raw])
        self.assertNotIn(marker, json.dumps(out))
        self.assertEqual(raw, original)
        self.assertEqual(out["curves"][0]["label"], "Température ambiante")

    def test_mode_cannot_relabel_a_replay_as_local_or_publish_raw_entity_names(self):
        marked = {"schema_version": 1, "mode": "replay", "events": []}
        with self.assertRaises(ValueError):
            journal.project(marked, mode="local", as_of=T)
        self.assertNotEqual(journal.from_candidate({"heating_journal_v3": marked}), marked)
        private_id = "climate.private_room"
        out = project([{"at": T, "rooms": [{"room": private_id}, {"room": "B", "label": private_id}],
                        "decision": {"room": private_id}, "samples": [{"id": "room_temperature",
                              "room": private_id, **measurement(20)}]}])
        self.assertNotIn(private_id, json.dumps(out))
        self.assertEqual(len(out["rooms"]), 1)
        self.assertEqual(out["rooms"][0]["label"], "B")

    def test_cumulative_fuel_model_is_not_an_interval_volume(self):
        out = project([{"at": T, "samples": [{"id": "fuel_estimated_total",
                       **measurement(300, "L", "estimated", source="fuel_counter")}]}])
        self.assertEqual(out["curves"][0]["points"][0]["value"], 300)
        self.assertIsNone(out["energy"]["measured_litres"]["value"])
        self.assertIsNone(out["energy"]["estimated_litres"]["value"])

    def test_unknowns_remain_distinct_from_measured_zero_and_rates_from_volume(self):
        sample = {"at": T, "energy": {"measured_litres": measurement(1, "L/h"),
                  "estimated_litres": measurement(0, "L", "estimated"),
                  "degree_hours": measurement(.2, "°C·h", "derived")}}
        energy = project([sample])["energy"]
        self.assertIsNone(energy["measured_litres"]["value"])
        self.assertEqual(energy["estimated_litres"]["value"], 0)
        self.assertEqual(energy["deficit_degree_hours"]["value"], .2)
        self.assertIsNone(energy["excess_degree_hours"]["value"])

    def test_counter_delta_requires_basis_and_model_cannot_fill_measured_litres(self):
        for origin, basis, expected in (("estimated", "counter_delta", None), ("derived", "model", None),
                                        ("derived", "counter_delta", 0.3), ("measured", None, 0.3)):
            with self.subTest(origin=origin, basis=basis):
                field = measurement(.3, "L", origin, basis=basis)
                out = project([{"at": T, "energy": {"measured_litres": field},
                                "samples": [{"id": "fuel_litres", **field}]}])
                self.assertEqual(out["energy"]["measured_litres"]["value"], expected)
                self.assertEqual(bool(out["curves"]), expected is not None)

    def test_deficit_excess_and_observed_unknown_duration_are_separate(self):
        energy = {"deficit_degree_hours": measurement(1.2, "°C·h", "derived"),
                  "excess_degree_hours": measurement(.3, "°C·h", "derived"),
                  "unknown_duration": measurement(20, "s", "derived"), "observed_duration": measurement(40, "s", "derived")}
        out = project([{"at": T, "energy": energy}])
        for name, raw in energy.items():
            self.assertEqual(out["energy"][name]["value"], raw["value"])
        self.assertEqual(out["energy"]["degree_hours"], out["energy"]["deficit_degree_hours"])

    def test_measured_and_forecast_solar_radiation_cannot_be_interchanged(self):
        measured = measurement(0, "W/m²", at=T)
        forecast = measurement(220, "W/m²", "estimated", at=T-60, valid_at=T+600, clock="retrieved_at")
        wx = project([{"at": T, "weather": {"measured_ghi": measured, "estimated_ghi": forecast}}])["weather"]
        self.assertEqual((wx["measured_ghi"]["value"], wx["estimated_ghi"]["value"]), (0, 220))
        self.assertEqual(wx["estimated_ghi"]["clock"], "retrieved_at")
        wx = project([{"at": T, "weather": {"measured_ghi": forecast, "estimated_ghi": measured}}])["weather"]
        self.assertTrue(all(m["value"] is None for m in wx.values()))

    def test_idle_head_cannot_establish_passive_inventory_or_power(self):
        raw = {"room": "A", "local_demand": "idle", "passive_emission": "possible"}
        def row(**fields):
            return project([{"at": T, "rooms": [{**raw, **fields}]}])["rooms"][0]
        self.assertEqual(row()["passive_emission"], "unknown")
        self.assertEqual(row(inventory_passive="confirmed_present")["passive_emission"], "possible")
        self.assertEqual(row(passive_emission="inactive")["passive_emission"], "unknown")
        self.assertEqual(row(passive_emission="inactive", circuit_pump="off")["passive_emission"], "inactive")
        self.assertEqual(row()["local_demand"], "idle")
        self.assertNotIn("radiator_flow", row())

    def test_confirmation_requires_its_own_event_and_chronological_command(self):
        confirmation = {"status": "confirmed", "kind": "return", "before_c": 22.5, "target_c": 23, "command_at": T+1}
        first = {"at": T, "decision": {"action": "restore"}, "confirmation": confirmation}
        second = {**first, "at": T+2, "decision": {"action": "restored"}}
        early = project([first, second], at=T)
        self.assertNotIn("confirmation", early["timeline"][0])
        complete = project([first, second])
        self.assertEqual(complete["timeline"][1]["confirmation"]["target_c"], 23)

    def test_multiple_rooms_keep_distinct_curves_and_deduplicate_sample_clock(self):
        def sample(room, temp):
            return {"id": "room_temperature", "room": room, **measurement(temp, at=T)}
        out = project([{"at": T, "samples": [sample("A", 19), sample("B", 20)]},
                       {"at": T+2, "samples": [sample("A", 19)]}])
        self.assertEqual([(c["room"], len(c["points"])) for c in out["curves"]], [("A", 1), ("B", 1)])

    def test_candidate_adaptation_has_no_litres_from_rate_or_leaked_ha_identifiers(self):
        secret = "private.id"
        raw = {"events": [{"at": T+2, "event": "palier_circuit_confirme_modbus", "zone": secret}],
               "circuit_decision_history": [{"at": T, "phase": "idle", "reason": "deux_rapports_ambiants_attendus",
                     "source": secret, "source_status": "deux_rapports_ambiants_attendus", "goal_c": 20,
                     "source_age_s": 10, "temperature_c": 21, "observed_setting_c": 23}],
               "circuit_c": {"day": {"owner": secret, "validated": {"at": T+2,
                    "cycles_apres": {"fioul_estime_l_h": 2.3}, "confort_deficit_degres_heures": {secret: .4}}}}}
        converted = journal.from_candidate(raw)
        out = journal.project(converted, mode="local", as_of=T+3)
        self.assertEqual(out["decision"]["action"], "veto")
        self.assertTrue(out["decision"]["resume_condition"])
        self.assertIsNone(out["energy"]["measured_litres"]["value"])
        self.assertIsNone(out["energy"]["estimated_litres"]["value"])
        self.assertEqual(out["energy"]["degree_hours"]["value"], .4)
        self.assertIsNone(out["decision"]["comfort_margin"]["value"])
        self.assertNotIn(secret, json.dumps(out))
        old = journal.project(converted, mode="local", as_of=T)
        self.assertIsNone(old["energy"]["degree_hours"]["value"])

    def test_candidate_prefers_versioned_data_and_ignores_unrelated_secrets(self):
        new = {"schema_version": 1, "events": [{"at": T, "decision": {"action": "manual"}}]}
        raw = {"heating_journal_v3": new, "circuit_decision_history": [{"at": T, "reason": "obsolete_reason"}]}
        out = journal.project(journal.from_candidate(raw), mode="local", as_of=T)
        self.assertEqual(out["decision"]["action"], "manual")
        self.assertNotIn("obsolete_reason", json.dumps(out))
        raw["heating_journal_v3"] = {"schema_version": 99}
        old = journal.project(journal.from_candidate(raw), mode="local", as_of=T)
        self.assertEqual(old["decision"]["reason"], "obsolete_reason")
