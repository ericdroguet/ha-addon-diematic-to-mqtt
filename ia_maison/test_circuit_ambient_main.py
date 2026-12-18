"""Replay real add-on startup, acquisition, circuit decisions and MQTT ownership offline."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import app
import house_control as h
import inertia
import test_boost_fixtures as lab
from test_supervised_transport import Response


SCHEDULE = "schedule.lab_day"
TOPIC = "lab/bridge/zoneC/verified/set"
GATE = "b" * 32


class CircuitAmbientMainTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        # The hydraulic sampler uses fixed lookup keys. Bind these channels to
        # the same simulated REST rows as the bridge; all wire IDs are lab IDs.
        keys = {"ext_temp", "boiler_temp", "burner_stage1_command", "burner_stage2_command",
                "zone_c_pump", "hot_water_pump"}
        self.channels = {key: eid.split(".")[0] + ".lab_" + key
                         for eid, key in app.DIEMATIC_KEYS.items() if key in keys}
        bindings = {eid: self.channels[key] for eid, key in app.DIEMATIC_KEYS.items() if key in keys}
        bindings.update({h.FUEL_TOTAL: "sensor.lab_energy", "switch.chauffe_eau": "switch.lab_tank"})
        self.enterContext(patch.dict(lab._READ_BINDINGS, bindings))
        lab.use_synthetic_entities(self)
        self.rows = lab.snapshot()
        self.now = lab.T
        self.minute = 0
        self.active_seen = False
        self.retained_seen = False
        self.reads_this_minute = 0
        self.changed_on_reread = False
        self.actions = []
        self.journals = []
        self.applied = []
        self.rejected = []
        self.pending = None
        self.template_reads = 0
        self.rows[lab.CIRCUIT_MODE]["state"] = "PERM JOUR"
        self.rows[lab.ROOM_D]["attributes"]["current_temperature"] = 19.8
        lab.put(self.rows, h.NIGHT, 23)
        lab.put(self.rows, SCHEDULE, "on", next_event=lab.iso(lab.T + 9*3600))
        self.rows[SCHEDULE]["last_changed"] = lab.iso(lab.T-3600)
        self.proof = self.rows[h.PROOF]["attributes"]
        self.proof.update(zone_c_native_regime="day", zone_c_owners={}, zone_c_day=23., zone_c_night=23.,
                          zone_c_bridge={"gate": GATE, "state": "ready"}, zone_c_command_topic=TOPIC,
                          zone_c_target_temp=52., boiler_target_temp=56., zone_c_max_departure=70.,
                          boiler_max_temp=75.)

    def read_states(self):
        self.reads_this_minute += 1
        lab.advance(self.rows, self.now)
        if self.scenario.startswith("valeric"):
            for eid, value in (("sensor.ext_temp", 4.5), ("sensor.zone_c_departure_temp", 52.),
                               ("binary_sensor.zone_c_pump", "on"), ("binary_sensor.hot_water_pump", "off")):
                lab.put(self.rows, eid, value, self.now)
        lab.put_flow_proof(self.rows, self.now, self.minute + 1)
        self.rows[h.WILO+"compteur_vie_module"]["state"] = str(30000 + self.minute)
        # Four comparable burner cycles per 40 minutes, observed by the real
        # hydraulic tracker. A warm-up does not pre-populate any decision history.
        burner = self.minute % 10
        self.proof.update(burner_stage1_command="on" if 1 <= burner <= 5 else "off",
                          burner_stage2_command="off", boiler_temp=60. + min(burner, 10-burner))
        for key, eid in self.channels.items():
            lab.put(self.rows, eid, self.proof[key], self.now)
        lab.put(self.rows, "switch.lab_tank", "off", self.now)
        lab.put(self.rows, h.FUEL_TOTAL, 10 + self.minute * .015, self.now)
        lab.put(self.rows, lab.WEATHER, "cloudy", self.now, cloud_coverage=70)
        lab.put(self.rows, "sun.sun", "above_horizon", self.now, elevation=20, azimuth=170)
        lab.put(self.rows, inertia.WX, "on", self.now, issued=lab.iso(self.now),
                hourly=[{"time": lab.iso(self.now+1800), "temp": 5., "ghi": 80}])
        if self.scenario == "other_cold_after_retention" and self.retained_seen:
            self.rows[lab.ROOM_B]["attributes"].update(current_temperature=20.9, hvac_action="idle")
        if self.scenario == "mixed_rooms":
            self.rows[lab.ROOM_A]["attributes"].update(current_temperature=21.7 + self.minute/200, hvac_action="idle")
            self.rows[lab.ROOM_B]["attributes"].update(current_temperature=20.7, hvac_action="idle")
            lab.put(self.rows, "cover.lab_shade", "closed", self.now, current_position=0)
        if self.scenario == "manual_last_read" and self.active_seen and self.reads_this_minute > 1:
            self.change_at_bridge()
            self.changed_on_reread = True
        probe = h.SALON_PROBE
        if self.scenario == "single" and self.minute < self.last_minute:
            self.rows.pop(probe, None)
        else:
            reported = lab.T if self.scenario == "frozen" else self.now
            temp = 20.8 if self.scenario == "cold" else 21.5
            if ((self.scenario in ("cold_after", "manual_last_read", "manual_at_bridge") and self.active_seen)
                or (self.scenario == "cold_after_retention" and self.retained_seen)):
                temp = 21.1
            if self.scenario == "conflicting_reread" and self.reads_this_minute > 1:
                self.changed_on_reread = True
                temp = 20.6
            attrs = {"device_class": "temperature", "unit_of_measurement": "°C"}
            if self.scenario == "unit_missing":
                del attrs["unit_of_measurement"]
            elif self.scenario == "class_mismatch":
                attrs["device_class"] = "humidity"
            lab.put(self.rows, probe, temp, reported, **attrs)
        return list(self.rows.values())

    def publish(self, request, timeout):
        self.assertEqual((request.get_method(), request.full_url), ("POST", h.ROOT+"/services/mqtt/publish"))
        envelope = json.loads(request.data)
        self.assertEqual((envelope["topic"], envelope["qos"], envelope["retain"]), (TOPIC, 1, False))
        cmd = json.loads(envelope["payload"])
        journal = json.loads((self.root/"house_control.json").read_text())
        self.assertEqual((journal["circuit_command"], cmd["gate"], cmd["regime"]), (cmd["id"], GATE, "day"))
        self.assertIn(journal["phase"], ("pending", "returning"))
        self.assertTrue(self.now < cmd["expires"] <= self.now + 90)
        self.actions.append(cmd)
        self.journals.append(journal)
        self.pending = cmd
        return Response(request.full_url, {})

    def render_report(self, request, timeout):
        self.assertEqual((request.get_method(), request.full_url), ("POST", h.ROOT+"/template"))
        self.template_reads += 1
        row = self.rows[h.SALON_PROBE]
        return Response(request.full_url, [{"entity_id": h.SALON_PROBE, "state": row["state"],
                        "context": row["context"]["id"], "reported": row["last_reported"],
                        "updated": row["last_updated"]}])

    def next_poll(self, event, _timeout):
        result = app.STATUS["house_control"]
        self.assertIsNone(result["error"])
        self.assertIsNone(app.STATUS["last_error"])
        self.active_seen |= result["session"]["phase"] == "active"
        self.retained_seen |= result["session"].get("reason") == "palier_circuit_conserve"
        self.reads_this_minute = 0
        if self.pending is not None:
            cmd = self.pending
            self.pending = None
            if self.scenario == "manual_at_bridge" and cmd["target"] == 230:
                self.change_at_bridge()
            # The transport can receive a request after a manual intervention.
            # The simulated bridge compares gate, live register and owner at execution.
            if (cmd["gate"], cmd["before"], cmd["owner"]) == (
                    self.proof["zone_c_bridge"]["gate"], round(self.proof["zone_c_day"]*10),
                    self.proof["zone_c_owners"].get("day")):
                self.applied.append(cmd)
                target = cmd["target"]/10
                water = 52 + (target-23)*3
                self.proof.update(zone_c_day=target, zone_c_target_temp=water, zone_c_departure_temp=water)
                self.proof["zone_c_owners"]["day"] = cmd["id"]
                self.rows[h.DAY]["state"] = str(target)
            else:
                self.rejected.append(cmd)
        elif self.scenario == "manual" and self.active_seen:
            self.change_at_bridge()
        self.minute += 1
        self.now += 60
        if self.minute > self.last_minute:
            event.set()

    def change_at_bridge(self):
        self.proof["zone_c_day"] = 24.
        self.rows[h.DAY]["state"] = "24.0"
        self.proof["zone_c_owners"].pop("day", None)

    def replay(self, scenario, *, configured=True, minutes=62, valeric_danfoss=False):
        self.scenario, self.last_minute = scenario, minutes
        opts = {"house_control_enabled": True, "circuit_c_adaptive_enabled": True,
                "circuit_c_schedule": SCHEDULE}
        profiles = {"schema": 1, "rooms": {room: {} for room in h.DANFOSS}}
        if scenario == "mixed_rooms":
            profiles["rooms"][lab.ROOM_A] = {"covers": ["cover.lab_shade"]}
        (self.root/"thermal_profiles.json").write_text(json.dumps(profiles))
        if valeric_danfoss:
            opts["chambre_valeric_danfoss"] = True
        if scenario.startswith("valeric"):
            (self.root/"house_control.json").write_text(json.dumps(
                {"schema": 1, "phase": "idle", "circuit_eve_expected": True}))
            lab.add_paired_room(self.rows, self.now, temp=18.)
            self.rows[h.EVE]["state"] = "unavailable"
            self.rows[h.EVE_AUTOMATION]["state"] = "off"
            lab.put(self.rows, app.VALERIC_EVE_PROBE, 18., self.now, device_class="temperature")
            self.enterContext(patch.dict(h.DANFOSS, {h.VALERIC: "select.lab_valeric_mode"}))
            attrs = dict(self.rows[lab.ROOM_A]["attributes"], away_setpoint=19.)
            lab.put(self.rows, h.VALERIC, "auto", self.now, **attrs)
            lab.put(self.rows, h.DANFOSS[h.VALERIC],
                    "manual" if scenario == "valeric_manual" else "schedule", self.now)
        if configured:
            opts["circuit_c_ambient_sources"] = ["salon_tv_eve"]
        path = self.root/"options.json"
        path.write_text(json.dumps(opts))
        with (
            patch.multiple(app, DATA=self.root, STATUS={}, CATALOG={}, KNOWLEDGE=None, PROFILES=None,
                           SUPERVISED_WEB=app.SupervisedWeb(), DECISION_PREVIEW=app.Preview()),
            patch.object(app, "Path", side_effect=lambda value: path if value == "/data/options.json" else Path(value)),
            patch.dict(app.os.environ, {"SUPERVISOR_TOKEN": "lab-token"}),
            patch.object(app, "read_states", self.read_states),
            patch.object(app, "_safe_opener", return_value=self.render_report),
            patch.object(h, "_safe_opener", return_value=self.publish),
            patch.object(h.Backend, "clear", return_value=True),
            patch.object(app, "ThreadingHTTPServer"), patch.object(app.threading.Thread, "start"),
            patch.object(app.threading.Event, "wait", lambda event, delay: self.next_poll(event, delay)),
            patch.object(app.signal, "signal"), patch.object(app.time, "time", lambda: self.now),
            patch.object(app.logging, "basicConfig"), patch.object(app, "archive", return_value=0),
            patch("socket.getaddrinfo", side_effect=AssertionError("network disabled")) as dns,
            patch("socket.socket.connect", side_effect=AssertionError("network disabled")) as network,
        ):
            app.main()
            dns.assert_not_called()
            network.assert_not_called()
            self.addon_status = dict(app.STATUS)
            self.addon_catalog = dict(app.CATALOG)
            return app.STATUS["house_control"]

    def test_configured_source_allows_one_step_and_attributed_return(self):
        view = self.replay("cold_after")
        self.assertEqual([(c["before"], c["target"]) for c in self.actions], [(230,225),(225,230)],
                         view["decision"]["adaptive_circuit"])
        self.assertEqual(self.actions, self.applied)
        lower, restore = self.actions
        self.assertIsNone(lower["owner"])
        self.assertEqual(restore["owner"], lower["id"])
        self.assertNotEqual(lower["id"], restore["id"])
        self.assertTrue(self.active_seen)
        context = self.journals[0]["order"]["context"]
        self.assertEqual(context["comfort_sources"], {h.SALON: h.SALON_PROBE})
        self.assertEqual(self.journals[1]["circuit_failure"], "confort_degrade")
        done = json.loads((self.root/"house_control.json").read_text())
        self.assertEqual((done["phase"], done["reason"]), ("idle", "repli_circuit_confirme"))
        self.assertEqual((done["circuit_c"]["day"]["value"], done["circuit_c"]["day"]["owner"]),
                         (23., restore["id"]))

    def test_valeric_danfoss_replaces_even_latched_eve_at_app_entry(self):
        view = self.replay("valeric", valeric_danfoss=True)
        self.assertIsNone(view["error"])
        self.assertEqual(view["session"]["chambre_valeric_source"], h.VALERIC)
        self.assertIn(h.VALERIC, view["decision"]["zones"])
        self.assertIn(h.VALERIC, self.addon_status["room_predictions"])
        self.assertNotIn(h.EVE, self.addon_status["room_predictions"])
        self.assertNotIn(app.VALERIC_EVE_PROBE, self.addon_catalog)
        self.assertNotIn(h.EVE, view["decision"]["zones"])
        self.assertNotIn(h.EVE, view["decision"]["room_gains"])
        self.assertNotIn(h.EVE, view["decision"]["adaptive_circuit"]["rooms_missing"])
        self.assertEqual([(c["before"], c["target"]) for c in self.actions], [(230, 225)])
        self.assertEqual(self.journals[0]["order"]["context"]["goals"][h.VALERIC], 21.5)
        self.assertNotIn(h.EVE, self.journals[0]["order"]["context"]["goals"])

    def test_valeric_opt_in_respects_native_manual_mode_at_app_entry(self):
        view = self.replay("valeric_manual", valeric_danfoss=True)
        self.assertIsNone(view["error"])
        self.assertEqual(self.actions, [])
        self.assertEqual(view["decision"]["excluded"][h.VALERIC], "manuel_preserve")
        self.assertIn(h.VALERIC, view["decision"]["adaptive_circuit"]["rooms_missing"])
        self.assertNotIn(h.EVE, view["decision"]["adaptive_circuit"]["rooms_missing"])

    def test_valeric_no_opt_in_still_requires_eve(self):
        view = self.replay("valeric")
        self.assertIsNone(view["error"])
        self.assertEqual(view["session"]["chambre_valeric_source"], h.EVE)
        self.assertEqual(self.actions, [])
        self.assertNotIn(h.VALERIC, view["decision"]["zones"])
        self.assertNotIn(h.VALERIC, self.addon_status["room_predictions"])
        self.assertIn(h.EVE, view["decision"]["adaptive_circuit"]["rooms_missing"])

    def test_default_requires_agreement(self):
        self.replay("warm", configured=False)
        self.assertEqual(self.actions, [])

    def test_cold_configured_source_vetoes_reduction(self):
        self.replay("cold")
        self.assertEqual(self.actions, [])

    def test_single_configured_source_report_vetoes_reduction(self):
        view = self.replay("single")
        self.assertEqual(view["decision"]["adaptive_circuit"]["ambient_source_status"],
                         "deux_rapports_ambiants_attendus")
        self.assertEqual(self.actions, [])

    def test_repeated_frozen_report_vetoes_reduction(self):
        view = self.replay("frozen")
        self.assertGreater(self.template_reads, 0)
        self.assertEqual(view["decision"]["adaptive_circuit"]["ambient_source_status"],
                         "source_ambiante_indisponible")
        self.assertEqual(self.actions, [])

    def test_external_change_after_confirmation_is_preserved(self):
        view = self.replay("manual")
        self.assertEqual([c["target"] for c in self.actions], [225], view["decision"]["adaptive_circuit"])
        self.assertTrue(self.active_seen)
        self.assertEqual(self.rows[h.DAY]["state"], "24.0")
        self.assertEqual(view["session"]["phase"], "attention")
        self.assertEqual(view["session"]["reason"], "consigne_externe_ou_preuve_circuit_perdue")

    def test_conflicting_temperature_on_final_reread_vetoes_mqtt(self):
        self.replay("conflicting_reread")
        self.assertTrue(self.changed_on_reread)
        self.assertEqual(self.actions, [])

    def test_deficit_after_retention_returns_only_the_owned_step(self):
        view = self.replay("cold_after_retention", minutes=170)
        self.assertTrue(self.retained_seen)
        validated = self.journals[-1]["circuit_c"]["day"]["validated"]
        self.assertGreaterEqual(validated["at"] - validated["observation_at"], 90 * 60)
        self.assertGreaterEqual(validated["cycles_avant"]["cycles"], 3)
        self.assertEqual(validated["cycles_avant"]["cycles"], validated["cycles_apres"]["cycles"])
        self.assertEqual(validated["energy"], "gain_non_etabli")
        self.assertEqual([c["target"] for c in self.actions], [225, 230], view["decision"]["adaptive_circuit"])
        self.assertEqual(self.actions[1]["owner"], self.actions[0]["id"])
        record = json.loads((self.root/"house_control.json").read_text())["circuit_c"]["day"]
        self.assertEqual((record["value"], record["owner"]), (23., self.actions[1]["id"]))

    def test_idle_room_still_warming_with_closed_shade_cannot_vote_for_whole_circuit(self):
        view = self.replay("mixed_rooms")
        decision = view["decision"]
        self.assertGreater(decision["zones"][lab.ROOM_A]["slope_30m"], 0)
        self.assertGreater(decision["zones"][lab.ROOM_B]["gap"], .45)
        rooms = decision["circuit_decision_trace"]["comfortable_idle_rooms"]
        self.assertEqual(rooms[lab.ROOM_A], {"reason": "cible_atteinte_sans_demande",
                                           "local_gain": "apport_possible_non_quantifie"})
        self.assertNotIn(lab.ROOM_B, rooms)
        self.assertEqual(self.actions, [])

    def test_manual_change_seen_on_final_read_blocks_the_return(self):
        self.replay("manual_last_read")
        self.assertTrue(self.changed_on_reread)
        self.assertEqual([cmd["target"] for cmd in self.actions], [225])
        self.assertEqual(self.proof["zone_c_day"], 24.)
        self.assertEqual(self.proof["zone_c_owners"], {})

    def test_bridge_refuses_stale_owner_after_last_read(self):
        view = self.replay("manual_at_bridge")
        self.assertEqual([cmd["target"] for cmd in self.applied], [225])
        self.assertEqual([cmd["target"] for cmd in self.rejected], [230])
        self.assertEqual(self.rejected[0]["owner"], self.applied[0]["id"])
        self.assertEqual(self.proof["zone_c_day"], 24.)
        self.assertEqual(view["session"]["phase"], "attention")

    def test_other_idle_room_can_reverse_an_owned_retained_reduction(self):
        view = self.replay("other_cold_after_retention", minutes=170)
        self.assertTrue(self.retained_seen)
        self.assertEqual([c["target"] for c in self.applied], [225, 230], view["decision"]["adaptive_circuit"])
        lower, restore = self.applied
        self.assertEqual(restore["owner"], lower["id"])
        saved = json.loads((self.root/"house_control.json").read_text())
        self.assertEqual((saved["phase"], saved["reason"]), ("idle", "repli_circuit_confirme"))
        self.assertEqual((saved["circuit_c"]["day"]["value"], saved["circuit_c"]["day"]["owner"]),
                         (23., restore["id"]))

    def test_missing_unit_blocks_ambient_source(self):
        self.replay("unit_missing")
        self.assertEqual(self.actions, [])

    def test_wrong_device_class_blocks_ambient_source(self):
        self.replay("class_mismatch")
        self.assertEqual(self.actions, [])
