import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import heating_journal
import heating_observations as observations
import house_control
import weather_forecast
from wilo_flow_proof import FLOW, FLOW_PROOF


T = int(datetime(2040, 1, 2, 12, tzinfo=timezone.utc).timestamp())
CLIMATE, PROBE = "climate.lab_room", "sensor.lab_probe"
COUNTER, PAIR = "sensor.lab_runtime_estimate", "climate.lab_pair"


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


def row(state, at, **attrs):
    return {"state": state, "attributes": attrs, "last_reported": iso(at), "last_updated": iso(at)}


def climate(at, temperature=18, goal=20, action="heating", **attrs):
    return row("auto", at, current_temperature=temperature, temperature=goal, hvac_action=action, **attrs)


def ambient(at, temperature=21, **attrs):
    return row(str(temperature), at, device_class="temperature",
               **{"unit_of_measurement": "°C", **attrs})


def bridge(at, **data):
    return row(str(at), at, read_at=at, **data)


def samples(event, key):
    return [s for s in event["samples"] if s["id"] == key]


class CaptureTest(unittest.TestCase):
    def setUp(self):
        self.house = SimpleNamespace(DANFOSS={CLIMATE: "select.lab_mode"}, EVE=PAIR,
                                     SALON=CLIMATE, SALON_PROBE=PROBE, PROOF=house_control.PROOF,
                                     FUEL_TOTAL=COUNTER, modbus_proof=house_control.modbus_proof,
                                     LEAD="climate.lab_lead", FOLLOWER="climate.lab_follow",
                                     circuit_eve_present=lambda rows: PAIR in rows,
                                     circuit_rooms=lambda *args, **kwargs: ({}, [PAIR]),
                                     wilo_data=lambda rows, now: {"valid": True})
        self.rows = {CLIMATE: climate(T-15), PROBE: ambient(T-10)}

    def capture(self, now=T, primary=True, clean=None):
        return observations.capture(self.rows, {"order": {"secret": "unexecuted"}},
                                    {"private_notes": "do not export"}, now, house=self.house,
                                    ambient_enabled=primary, clean_rows=clean)

    def test_icon_uses_one_native_report_and_never_falls_back_to_eve(self):
        def read():
            return observations.capture(self.rows, {}, {}, T, house=self.house,
                                        ambient_enabled=True, salon_icon_mode=True)["rooms"][0]
        self.rows[PROBE] = ambient(T, temperature=29)
        room = read()
        self.assertEqual(room["temperature"]["source"], "danfoss_icon")
        self.assertEqual(room["temperature"]["value"], 18)
        self.assertIsNone(room["head_temperature"])
        self.assertEqual(room["ambient_temperature"], room["temperature"])
        self.assertEqual(room["comfort_margin"]["value"], -2)
        for bad in (climate(T-901), climate(T+1), climate(T, restored=True),
                    climate(T, temperature_unit="°F"), {}, row("unavailable", T)):
            self.rows[CLIMATE] = bad
            self.assertIsNone(read()["temperature"])
            self.assertIsNone(read()["comfort_margin"])

    def test_room_retains_separate_sources_native_goal_and_demand_with_no_control(self):
        e = self.capture()
        room = e["rooms"][0]
        self.assertEqual((room["room"], room["label"]), ("room_01", "Pièce 01"))
        self.assertTrue(room["reference_room"])
        self.assertEqual(room["head_temperature"]["value"], 18)
        self.assertEqual((room["temperature"]["source"], room["temperature"]["at"]), ("room_probe", T-10))
        self.assertEqual((room["comfort_margin"]["value"], room["local_demand"]), (1, "heating"))
        self.assertEqual(samples(e, "room_target")[0]["at"], T-15)
        self.assertEqual(samples(e, "room_demand")[0]["value"], 1)
        self.assertEqual(self.capture(primary=False)["rooms"][0]["comfort_margin"]["value"], -2)
        for forbidden in (CLIMATE, PROBE, COUNTER, PAIR, "unexecuted", "do not export"):
            self.assertNotIn(forbidden, json.dumps(e, allow_nan=False))
        self.assertIsNone(e["decision"])
        self.assertEqual(room["inventory_passive"], "unknown")
        self.assertEqual(room["passive_emission"], "unknown")
        self.assertIsNone(e["energy"]["deficit_degree_hours"])

    def test_duplicate_poll_keeps_state_times_and_conflicting_or_missing_evidence_is_unknown(self):
        before = copy.deepcopy(self.rows)
        origin = self.capture()
        self.assertEqual(origin["samples"], self.capture(T+60)["samples"])
        self.assertEqual(self.rows, before)
        del self.rows[PROBE]["last_reported"]
        self.assertEqual(self.capture()["rooms"][0]["temperature"]["clock"], "last_updated")
        for invalid in (ambient(T+1), ambient(T-901), ambient(T, restored=True),
                        ambient(T, unit_of_measurement="°F"), "incomplete", {}):
            self.rows[PROBE] = invalid
            room = self.capture()["rooms"][0]
            self.assertIsNone(room["temperature"])
            self.assertIsNone(room["comfort_margin"])
        self.rows[PROBE] = ambient(T)
        self.rows[PROBE]["last_updated"] = iso(T+1)
        self.assertIsNone(self.capture()["rooms"][0]["temperature"])
        self.rows[PROBE] = ambient(T-180)
        self.assertIsNotNone(self.capture()["rooms"][0]["temperature"])
        self.assertIsNone(self.capture()["rooms"][0]["comfort_margin"])
        self.rows[CLIMATE] = climate(T, temperature_unit="°F")
        self.assertIsNone(self.capture(primary=False)["rooms"][0]["temperature"])

    def test_meter_bridge_forecast_receipt_and_validity_stay_distinct(self):
        acquired, fetched = T-20, T-600
        self.rows[self.house.PROOF] = bridge(acquired, ext_temp=4.2, zone_c_departure_temp=45,
            zone_c_target_temp=47, zone_c_day=23, zone_c_native_regime="day", zone_c_pump="on",
            burner_stage1_command="on", burner_stage2_command="off")
        clean = {weather_forecast.ENTITY: {"q": "ok", "a": {"retrieved_at": fetched, "hourly": {
            str(T+3600): {"temp": 8.2, "ghi": 110, "wind": None, "cloud": None}}}}}
        e = self.capture(T+1, clean=clean)
        self.assertEqual((e["weather"]["measured_outside"]["at"],
                          e["weather"]["measured_outside"]["value"]), (acquired, 4.2))
        predicted = e["weather"]["estimated_outside"]
        self.assertEqual((predicted["at"], predicted["valid_at"], predicted["value"],
                          predicted["clock"]), (fetched, T+3600, 8.2, "retrieved_at"))
        self.assertEqual(e["weather"]["estimated_ghi"]["origin"], "estimated")
        self.assertIsNone(e["weather"]["measured_ghi"])
        self.assertEqual(samples(e, "circuit_setting")[0]["value"], 23)
        self.assertEqual(samples(e, "burner")[0]["value"], 1)
        self.assertEqual(e["rooms"][0]["circuit_pump"], "on")
        self.assertEqual(samples(e, "flow_target")[0]["at"], acquired)
        self.assertIsNone(self.capture(T+200, clean=clean)["weather"]["measured_outside"])
        clean[weather_forecast.ENTITY]["a"]["retrieved_at"] = T+200
        self.assertIsNone(self.capture(clean=clean)["weather"]["estimated_ghi"])

    def test_diematic_scalar_keeps_its_state_clock_without_an_acquisition_proof(self):
        self.rows[observations.OUTDOOR] = row("4", T-50, unit_of_measurement="°C")
        e = self.capture()
        self.assertEqual((e["weather"]["measured_outside"]["at"], e["weather"]["measured_outside"]["clock"]),
                         (T-50, "last_reported"))
        self.rows[self.house.PROOF] = bridge(T+1, ext_temp=9)
        self.assertEqual(self.capture()["weather"]["measured_outside"]["value"], 4)

    def test_fuel_estimate_is_an_index_never_measured_interval_litres(self):
        self.rows[COUNTER] = row("100", T-35, unit_of_measurement="L")
        e = self.capture()
        point = samples(e, "fuel_estimated_total")[0]
        self.assertEqual((point["value"], point["at"], point["origin"]), (100, T-35, "estimated"))
        self.assertIsNone(e["energy"]["measured_litres"])
        self.assertIsNone(e["energy"]["estimated_litres"])
        self.rows[COUNTER]["attributes"]["unit_of_measurement"] = "m³"
        self.assertEqual(samples(self.capture(), "fuel_estimated_total"), [])

    def test_total_power_requires_independent_flow_and_both_coherent_temperature_sources(self):
        supply, ret = "sensor.lab_supply", "sensor.lab_return"
        self.rows[FLOW] = row("1", T)
        self.rows[FLOW_PROOF] = row(json.dumps({"value": 1., "acquired_at": iso(T-5),
            "session": "0"*12 + "4" + "0"*3 + "8" + "0"*15, "sequence": 2}), T-5)
        self.rows[supply] = row("40", T-10, unit_of_measurement="°C")
        self.rows[ret] = row("35", T-3, unit_of_measurement="°C")
        with patch.multiple(observations.hydraulic, D=supply, R=ret):
            e = self.capture()
            p = samples(e, "circuit_power")[0]
            self.assertEqual((p["value"], p["unit"], p["source"], p["origin"], p["at"]),
                             (5.815, "kW", "wilo", "estimated", T-3))
            self.assertNotIn("room", p)
            self.rows[ret] = row("35", T-150, unit_of_measurement="°C")
            self.assertIsNone(self.capture()["energy"]["circuit_power"])
            del self.rows[FLOW_PROOF]
            self.assertIsNone(self.capture()["energy"]["circuit_power"])

    def test_visible_labels_are_generic_for_people_and_unknown_laboratory(self):
        self.assertEqual(observations.room_label("climate.sejour", 3), "Séjour")
        self.assertEqual(observations.room_label("climate.chambre_lab", 5), "Chambre 05")
        self.assertEqual(observations.room_label("climate.lab_any", 6), "Pièce 06")

    def test_eve_zone_requires_all_three_reports_and_native_group_protection(self):
        self.assertEqual(len(self.capture()["rooms"]), 1)
        def capture_group():
            return observations.capture(self.rows, {}, {"circuit_eve_expected": True}, T,
                                        house=self.house, ambient_enabled=True)["rooms"][-1]
        self.assertIsNone(capture_group()["temperature"])
        for eid in (PAIR, self.house.LEAD, self.house.FOLLOWER):
            self.rows[eid] = climate(T)
        self.assertIsNone(capture_group()["temperature"])
        self.house.circuit_rooms = lambda *args, **kwargs: ({PAIR: {"vote": True}}, [])
        self.assertEqual(capture_group()["temperature"]["source"], "thermostat_group")
        self.rows[self.house.FOLLOWER]["attributes"]["restored"] = True
        self.assertIsNone(capture_group()["temperature"])

    def test_inventory_loader_rejects_ambiguous_undated_future_and_unbounded_input(self):
        def zone(room, status="confirmed_present", when=None, location="room"):
            return {"room": room, "location": location, "status": status,
                    "verified_at": iso(T-60) if when is None else when}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "verified.json"
            self.assertEqual(observations.load_passive_inventory(path, T), {})
            zones = [zone("room_01"), zone("room_01", status="confirmed_absent"),
                     zone("room_02", when=iso(T+1)), zone("room_03", when=""),
                     zone("room_04", location="circulation"), zone("climate.lab"),
                     zone("room_05", status="guessed"), zone("room_06", status="confirmed_absent")]
            path.write_text(json.dumps({"schema": 1, "zones": zones}))
            self.assertEqual(observations.load_passive_inventory(path, T), {
                ("room_04", "circulation"): ("confirmed_present", T-60),
                ("room_06", "room"): ("confirmed_absent", T-60)})
            for raw in (b"{", b" " * (observations.INVENTORY_BYTES+1),
                        json.dumps({"schema": 1, "zones": [zones[0]]*65}).encode(),
                        b'{"schema":1,"schema":1,"zones":[]}'):
                path.write_bytes(raw)
                self.assertEqual(observations.load_passive_inventory(path, T), {})

    def test_local_circulation_is_separate_from_an_unknown_room_and_has_no_room_temperature(self):
        self.rows[self.house.PROOF] = bridge(T-2, zone_c_pump="on")
        inventory = {("room_01", "circulation"): ("confirmed_present", T-100),
                     ("room_67", "room"): ("confirmed_present", T-100)}
        def view(inv):
            event = observations.capture(self.rows, {}, {}, T, house=self.house, ambient_enabled=True,
                                         passive_inventory=inv)
            return heating_journal.project({"schema_version": 1, "events": [event]},
                                           mode="local", as_of=T)["rooms"]
        self.assertEqual(len(view(inventory)), 1)
        room, = view(inventory)
        self.assertEqual((room["inventory_passive"], room["passive_emission"]), ("unknown", "unknown"))
        self.assertEqual((room["circulation_inventory"], room["circulation_emission"],
                          room["circulation_verified_at"]), ("confirmed_present", "possible", iso(T-100)))
        self.assertFalse(any("temperature" in k or "flow" in k for k in room if k.startswith("circulation")))
        self.rows[self.house.PROOF] = bridge(T-2, zone_c_pump="off")
        self.assertEqual(view(inventory)[0]["circulation_emission"], "inactive")
        inventory[("room_01", "room")] = ("confirmed_absent", T-90)
        self.assertEqual(view(inventory)[0]["inventory_passive"], "confirmed_absent")
        inventory[("room_01", "circulation")] = ("confirmed_present", T+1)
        self.assertEqual(view(inventory)[0]["circulation_inventory"], "unknown")
        self.assertIsNone(view(inventory)[0]["circulation_verified_at"])

    def test_local_projection_refuses_an_undated_or_future_assertion(self):
        row = {"room": "room_01", "inventory_passive": "confirmed_present",
               "passive_emission": "possible", "circuit_pump": "on"}
        for date in (None, iso(T+1)):
            data = {"schema_version": 1, "events": [{"at": T, "rooms": [dict(row, inventory_verified_at=date)]}]}
            room, = heating_journal.project(data, mode="local", as_of=T+300)["rooms"]
            self.assertEqual(room["inventory_passive"], "unknown")
            self.assertEqual(room["passive_emission"], "unknown")
            self.assertIsNone(room["inventory_verified_at"])
