import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import circuit_c
import house_control as h
from test_house_control import T, advance, cold, iso, put, put_flow_proof, snapshot

SCHEDULE = "schedule.diematic_c"
TOPIC = "heating/boiler/zoneC/verified/set"
GATE = "a"*32


class Response:
    def geturl(self):
        return h.ROOT + "/services/mqtt/publish"

    def getcode(self):
        return 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


class CircuitFixture:
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)/"journal.json"
        self.rows = snapshot()
        self.actions = []
        self.pending = None
        self.cycles = []
        self.regime = "day"
        self.cycle_context = "heating_only"
        self.cycle_minutes = 10
        self.fuel_per_hour = 1.2
        self.on_s = 270
        self.auto_probe = True
        self.origin = T
        self.config = circuit_c.Settings(schedule=SCHEDULE)
        self.backend = h.Backend("synthetic-token", self.open)
        self.backend.clear = lambda: True
        self.restart()
        self.weather = {"ghi":80, "sun":20, "outside_30m":4.5}
        substitute = patch.object(h,"environment",side_effect=lambda *args: self.weather)
        substitute.start()
        self.addCleanup(substitute.stop)
        put(self.rows,h.NIGHT,23.)
        put(self.rows,SCHEDULE,"on",next_event=iso(T+9*3600))
        self.rows[SCHEDULE]["last_changed"] = iso(T-3600)
        put(self.rows,h.SALON_PROBE,21.8)
        self.proof = self.rows[h.PROOF]["attributes"]
        self.proof.update(zone_c_day=23.,zone_c_night=23.,zone_c_native_regime="day",zone_c_owners={},
                          zone_c_bridge={"gate":GATE,"state":"ready"},
                          zone_c_command_topic=TOPIC,zone_c_target_temp=52.,boiler_target_temp=56.,boiler_temp=60.,
                          zone_c_max_departure=70.,boiler_max_temp=75.)

    def restart(self, **operator):
        self.house = h.Coordinator(self.path,self.backend,True,adaptive_c=self.config,**operator)
        previous = getattr(self,"last_tick",self.origin)
        self.house.decision.probe_history.extend([(previous-360,21.8),(previous-60,21.8)])

    def open(self, request, timeout):
        self.assertEqual(request.full_url,h.ROOT+"/services/mqtt/publish")
        data = json.loads(request.data)
        self.assertEqual((data["topic"],data["qos"],data["retain"]),(TOPIC,1,False))
        command = json.loads(data["payload"])
        record = json.loads(self.path.read_text())
        if command.get("operation"):
            self.assertEqual(command,record["circuit_request"])
        else:
            self.assertIn(record["phase"],("pending","returning"))
            self.assertEqual(command["id"],record["circuit_command"])
            self.assertEqual(abs(command["before"]-command["target"]),5)
        self.assertEqual(command["gate"],self.proof["zone_c_bridge"]["gate"])
        self.actions.append(command)
        self.pending = command
        return Response()

    def apply_command(self):
        command = self.pending
        self.pending = None
        regime = command["regime"]
        new = command["target"]/10
        self.proof["zone_c_"+regime] = new
        self.proof["zone_c_owners"][regime] = command["id"]
        self.rows[circuit_c.REGISTERS[regime]]["state"] = str(new)
        target = 52+(new-23)*3
        self.proof.update(zone_c_target_temp=target,zone_c_departure_temp=target)

    def tick(self, minute):
        now = self.origin+minute*60
        self.last_tick = now
        advance(self.rows,now)
        self.deliver_flow(now)
        self.rows[h.WILO+"compteur_vie_module"]["state"] = str(22000+minute)
        if self.auto_probe:
            self.rows[h.SALON_PROBE]["state"] = str(self.rows[h.SALON]["attributes"]["current_temperature"])
        if minute and minute%self.cycle_minutes==0:
            cycle_s = self.cycle_minutes*60
            self.cycles.append({
                "start":now-cycle_s, "next_start":now, "context":self.cycle_context,
                "electric_ecs_context":"off","room_target_changes":0,"peak_complete":True,"wilo_settings_changed":False,
                "observed_means":{"outdoor":self.proof["ext_temp"]},"on_s":self.on_s,"off_s":cycle_s-self.on_s,
                "boiler_stop_c":65.,"boiler_peak_c":67.,"fuel_coverage":1.,
                "fuel_l_observed":self.fuel_per_hour*cycle_s/3600,"duration_s":cycle_s,
            })
        return self.house.step(self.rows,{},now,cycles=self.cycles)

    def deliver_flow(self, acquired_at, *, reported_at=None):
        # A simulated acquisition each second gives older packets their original sequence.
        sequence = 1 + int(acquired_at - self.origin)
        put_flow_proof(self.rows, acquired_at, sequence, reported_at=reported_at)

    def start_trial(self):
        for minute in range(46):
            self.tick(minute)
        self.assertEqual(self.house.data["phase"],"pending")
        self.assertEqual(len(self.actions),1)
        self.apply_command()
        self.tick(46)
        self.assertEqual(self.house.data["phase"],"active")

class AdaptiveCircuitTest(CircuitFixture, unittest.TestCase):
    def test_retains_and_uses_next_lower_step_after_restart(self):
        self.start_trial()
        self.assertEqual(self.actions[0]["target"],225)
        for minute in range(47, 137):
            self.tick(minute)
        reference = self.house.data["circuit_c"]["day"]
        self.assertEqual(len(self.actions),1)
        self.assertEqual(reference["value"],22.5)
        self.assertEqual(reference["fallback"],23)
        self.assertEqual(reference["validated"]["cycles_apres"]["cycles"],8)
        self.assertAlmostEqual(reference["validated"]["water_step"],-1.5)
        self.restart()
        for minute in range(137, 183):
            self.tick(minute)
        self.assertEqual([command["target"] for command in self.actions],[225,220])
        self.assertEqual(self.actions[-1]["owner"],self.actions[0]["id"])

    def test_restart_does_not_promote_interrupted_trial_and_restores_once(self):
        self.start_trial()
        self.restart()
        self.tick(47)
        self.assertEqual([c["target"] for c in self.actions],[225,230])
        self.apply_command()
        self.tick(48)
        self.assertIsNone(self.house.data["circuit_c"]["day"]["validated"])
        self.assertEqual(self.house.data["phase"],"idle")

    def test_external_change_during_trial_is_preserved(self):
        self.start_trial()
        self.proof.update(zone_c_day=22.,zone_c_owners={})
        self.rows[h.DAY]["state"]="22"
        self.tick(47)
        self.assertEqual(self.house.data["phase"],"attention")
        self.assertEqual(len(self.actions),1)

    def test_unconfirmed_write_never_replayed_after_restart(self):
        for minute in range(46):
            self.tick(minute)
        self.restart()
        self.tick(49)
        self.assertEqual(self.house.data["phase"],"attention")
        self.assertEqual(len(self.actions),1)

    def test_off_during_ecs_then_verified_rollback(self):
        self.start_trial()
        self.proof["hot_water_pump"]="on"
        self.tick(47)
        self.assertEqual(len(self.actions),1)
        self.proof["hot_water_pump"]="off"
        self.tick(48)
        self.assertEqual([command["target"] for command in self.actions],[225,230])

    def test_no_raise_without_water_headroom_and_no_single_room_vote(self):
        def set_collective_deficit():
            for eid in list(h.DANFOSS)[:3]:
                cold(self.rows,eid)
        self.proof["boiler_target_temp"]=73.
        self.proof.update(zone_c_target_temp=42.,zone_c_departure_temp=42.)
        set_collective_deficit()
        # Prevent local actions from affecting the fixture.
        self.house.enabled=False
        for minute in range(46):
            decision = self.tick(minute)["decision"]
        self.assertEqual(decision["adaptive_circuit"]["upper"],23.)
        self.assertNotEqual(decision["duty"],"Circuit C")
        self.proof["boiler_target_temp"]=56.
        collective = self.tick(46)["decision"]
        self.assertEqual(collective["proposed"]["want"],23.5)
        for eid in h.DANFOSS:
            self.rows[eid]["attributes"].update(current_temperature=21.8,hvac_action="idle")
        cold(self.rows,"climate.salon_tv",19.8)
        for minute in range(47,64):
            single = self.tick(minute)["decision"]
        self.assertNotEqual(single["duty"],"Circuit C")

    def test_schedule_disagreement_and_auto_refuse_any_register_write(self):
        self.rows[SCHEDULE]["state"]="off"
        decision = self.tick(0)["decision"]
        self.assertEqual(decision["adaptive_circuit"]["reason"],"horaire_diematic_c_discordant")
        self.proof["zone_c_native_regime"] = None
        self.rows[SCHEDULE]["state"]="on"
        decision = self.tick(1)["decision"]
        self.assertEqual(decision["adaptive_circuit"]["reason"],"confort_natif_continu_non_confirme")
        self.assertEqual(self.actions,[])

    def test_raise_retained_only_after_collective_improvement(self):
        voters = list(h.DANFOSS)[:3]
        for eid in voters:
            cold(self.rows,eid)
        # Model a cool departure so individual thermostat boosts do not preempt the fixture.
        self.proof.update(zone_c_target_temp=42.,zone_c_departure_temp=42.)
        for minute in range(46):
            self.tick(minute)
        self.assertEqual(self.actions[0]["target"],235)
        self.apply_command()
        self.proof.update(zone_c_target_temp=43.5,zone_c_departure_temp=43.5)
        self.tick(46)
        for eid in voters:
            cold(self.rows,eid,21.3)
        for minute in range(47,137):
            self.tick(minute)
        self.assertEqual(self.house.data["circuit_c"]["day"]["value"],23.5)
        self.assertEqual(len(self.actions),1)

    def test_mixed_cycles_do_not_prove_energy_savings(self):
        self.start_trial()
        self.cycle_context = "mixed"
        for minute in range(47,226):
            self.tick(minute)
        record = self.house.data["circuit_c"]["day"]
        self.assertEqual(record["validated"]["energy"],"provisoire")
        self.assertEqual(record["validated"]["cycles_apres"]["cycles"],0)
        self.assertEqual(len(self.actions),1)

    def test_schedule_and_departure_following_are_required(self):
        del self.rows[SCHEDULE]
        decision = self.tick(0)["decision"]
        self.assertEqual(decision["adaptive_circuit"]["reason"],"horaire_diematic_c_non_confirme")
        put(self.rows,SCHEDULE,"on",next_event=iso(T+9*3600))
        self.rows[SCHEDULE]["last_changed"]=iso(T-3600)
        self.proof["zone_c_target_temp"]=61.
        decision=self.tick(1)["decision"]
        self.assertEqual(decision["adaptive_circuit"]["reason"],"depart_c_ne_suit_pas_sa_consigne")
        self.assertEqual(self.actions,[])

    def test_isolated_warm_probe_cannot_shrink_coverage_or_validate_trial(self):
        self.start_trial()
        self.auto_probe = False
        self.rows[h.SALON_PROBE]["state"] = "26"
        view = self.tick(47)
        self.assertIn(h.SALON,view["decision"]["adaptive_circuit"]["rooms_missing"])
        self.assertEqual(self.house.data["phase"],"returning")
        self.assertEqual(self.house.data["reason"],"mesure_confort_non_confirmee")
        self.assertIsNone(self.house.data.get("circuit_failure"))
        self.rows[h.SALON_PROBE]["state"] = "21.8"
        self.apply_command()
        self.tick(48)
        self.assertIsNone(self.house.data["circuit_c"]["day"]["validated"])

    def test_refused_reduction_survives_restart_and_delay_until_context_changes(self):
        self.start_trial()
        cold(self.rows,"climate.entree",20.8)
        self.tick(47)
        self.apply_command()
        self.tick(48)
        self.assertEqual(self.house.data["circuit_c"]["day"]["failures"][0]["reason"],"confort_degrade")
        self.rows["climate.entree"]["attributes"].update(current_temperature=21.8,hvac_action="idle")
        self.restart()
        for minute in range(49,280):
            view = self.tick(minute)
        self.assertEqual(view["decision"]["adaptive_circuit"]["reason"],"palier_refuse_dans_un_contexte_comparable")
        self.assertEqual(len(self.actions),2)
        self.rows[h.WILO+"consigne_bus_relative"]["state"]="65"
        for minute in range(280,326):
            self.tick(minute)
        self.assertEqual([action["target"] for action in self.actions],[225,230,225])

    def test_worse_fuel_and_shorter_cycles_trigger_reversal(self):
        self.start_trial()
        self.fuel_per_hour = 1.8
        self.on_s = 180
        for minute in range(47,137):
            self.tick(minute)
        self.assertEqual(self.house.data["reason"],"energie_defavorable")
        self.assertEqual([action["target"] for action in self.actions],[225,230])
        self.apply_command()
        self.tick(137)
        self.assertIsNone(self.house.data["circuit_c"]["day"]["validated"])

    def test_long_cycles_keep_comfort_separate_and_continue_comparison(self):
        self.cycle_minutes = 60
        for minute in range(181):
            self.tick(minute)
        self.assertEqual(len(self.actions),1)
        self.apply_command()
        self.tick(181)
        self.cycle_minutes = 75
        for minute in range(182,361):
            self.tick(minute)
        result = self.house.data["circuit_c"]["day"]["validated"]
        self.assertEqual(result["energy"],"provisoire")
        self.assertEqual(len(self.actions),1)
        for minute in range(361,451):
            self.tick(minute)
        result = self.house.data["circuit_c"]["day"]["validated"]
        self.assertEqual(result["energy"],"gain_non_etabli")
        self.assertTrue(result["comparison_complete"])
        self.assertEqual(result["cycles_apres"]["cycles"],3)

    def test_midnight_does_not_end_continuous_native_comfort_trial(self):
        self.origin = h.dt.datetime(2026,12,3,23,0,tzinfo=h.PARIS).timestamp()
        midnight = self.origin+3600
        self.rows[SCHEDULE]["attributes"]["next_event"] = iso(midnight)
        for eid in h.DANFOSS:
            self.rows[eid]["attributes"]["away_setpoint"]=21.5
        self.restart()
        self.start_trial()
        for minute in range(47,60):
            self.tick(minute)
        self.rows[SCHEDULE]["last_changed"] = iso(midnight)
        self.rows[SCHEDULE]["attributes"]["next_event"] = iso(midnight+86400)
        for minute in range(60,137):
            self.tick(minute)
        self.assertEqual(self.house.data["circuit_c"]["day"]["value"],22.5)
        self.assertEqual([action["regime"] for action in self.actions],["day"])

    def test_retained_lower_setting_loses_comfort_validation_in_new_context(self):
        self.start_trial()
        for minute in range(47,137):
            self.tick(minute)
        self.proof["ext_temp"] = 1.
        self.rows[h.WILO+"consigne_bus_relative"]["state"]="67"
        cold(self.rows,"climate.entree",20.6)
        self.house.enabled = False
        view = self.tick(137)["decision"]
        self.assertEqual(view["adaptive_circuit"]["comfort"],"a_reevaluer")
        self.assertEqual(view["proposed"]["zone"],"climate.entree")
        self.assertEqual(len(self.actions),1)

    def test_bridge_restart_requires_explicit_rearm_and_preserves_learning(self):
        self.start_trial()
        for minute in range(47,137):
            self.tick(minute)
        validation = self.house.data["circuit_c"]["day"]["validated"]
        restarted_gate = "b"*32
        self.proof.update(zone_c_owners={},zone_c_bridge={"gate":restarted_gate,"state":"ready"})
        self.proof["zone_c_day"] = 23.5
        self.rows[h.DAY]["state"] = "23.5"
        self.restart()
        view = self.tick(137)["decision"]
        self.assertEqual(view["adaptive_circuit"]["rearm_gate"],restarted_gate)
        self.assertEqual(len(self.actions),1)
        self.restart(rearm_c=restarted_gate+":22.5")
        self.tick(138)
        self.tick(139)
        self.assertEqual(len(self.actions),1)
        self.restart(rearm_c=restarted_gate+":23.5")
        self.tick(140)
        self.tick(141)
        request=self.actions[-1]
        self.assertEqual(request["operation"],"rearm")
        self.proof["zone_c_bridge"]={"gate":"c"*32,"state":"ready","id":request["id"],"value":235}
        self.tick(142)
        record=self.house.data["circuit_c"]["day"]
        self.assertEqual(record["value"],23.5)
        self.assertIsNone(record["owner"])
        self.assertEqual(record["validated"],validation)
        for minute in range(143,190):
            self.tick(minute)
        self.assertEqual(self.actions[-1]["target"],230)
        self.assertIsNone(self.actions[-1]["owner"])

    def test_bridge_restart_after_unconfirmed_write_never_replays_even_when_value_matches(self):
        for minute in range(46):
            self.tick(minute)
        self.apply_command()
        self.proof.update(zone_c_owners={},zone_c_bridge={"gate":"b"*32,"state":"ready"})
        self.restart()
        self.tick(46)
        self.assertEqual(self.house.data["phase"],"attention")
        self.assertEqual(self.house.data["reason"],"coupure_pont_rearmement_circuit_requis")
        self.assertEqual(len(self.actions),1)

    def test_uncertain_first_step_same_gate_requires_confirmed_stop_before_rearm(self):
        for minute in range(46):
            self.tick(minute)
        self.tick(49)
        self.assertEqual(self.house.data["phase"], "attention")
        self.restart(rearm_c=GATE+":23")
        self.tick(50)
        status = self.tick(51)["decision"]["adaptive_circuit"]
        self.assertEqual(status["reason"], "ordre_c_incertain_arret_confirme_requis")
        self.assertEqual(len(self.actions), 1)
        self.assertEqual(self.proof["zone_c_day"], 23.)

        self.restart(stop_c=True)
        self.tick(52)
        stop = self.actions[-1]
        self.assertEqual(stop["operation"], "stop")
        stopped_gate = "b"*32
        self.proof["zone_c_bridge"] = {"gate":stopped_gate, "state":"stopped", "id":stop["id"],
                                       "restoration":"no_owned_write"}
        status = self.tick(53)["decision"]["adaptive_circuit"]
        self.assertEqual(status["rearm_gate"], stopped_gate)
        self.restart(rearm_c=stopped_gate+":23")
        self.tick(54)
        self.assertEqual(len(self.actions), 2)
        self.tick(55)
        rearm = self.actions[-1]
        self.assertEqual((rearm["operation"], rearm["before"]), ("rearm", 230))
        self.proof["zone_c_bridge"] = {"gate":"c"*32, "state":"ready", "id":rearm["id"], "value":230}
        self.tick(56)
        self.assertEqual(self.house.data["phase"], "idle")
        self.assertIsNone(self.house.data["circuit_c"]["day"]["owner"])
        self.assertEqual([action.get("operation", "step") for action in self.actions], ["step", "stop", "rearm"])

    def test_uncertain_next_step_preserves_prior_owner_until_stop(self):
        self.start_trial()
        for minute in range(47, 183):
            self.tick(minute)
        self.assertEqual([action["target"] for action in self.actions], [225, 220])
        original_owner = self.proof["zone_c_owners"]["day"]
        self.assertEqual(original_owner, self.actions[0]["id"])
        self.tick(185)
        self.assertEqual(self.house.data["phase"], "attention")
        self.restart(rearm_c=GATE+":22.5")
        self.tick(186)
        status = self.tick(187)["decision"]["adaptive_circuit"]
        self.assertEqual(status["reason"], "ordre_c_incertain_arret_confirme_requis")
        self.assertEqual(self.proof["zone_c_owners"]["day"], original_owner)
        self.assertEqual(len(self.actions), 2)
        self.restart(stop_c=True)
        self.tick(188)
        self.assertEqual(self.actions[-1]["operation"], "stop")

    def test_stop_with_empty_adaptive_journal_disables_legacy_day_and_waits_for_bridge(self):
        self.config = None
        self.restart(stop_c=True)
        for minute in range(7):
            view = self.tick(minute)
        self.assertTrue(all(action["operation"]=="stop" for action in self.actions))
        self.assertNotIn("proposed",view["decision"])
        stop=self.actions[-1]
        self.proof["zone_c_bridge"]={"gate":"b"*32,"state":"stopped","id":stop["id"],
                                     "restoration":"no_owned_write"}
        view = self.tick(7)
        self.assertEqual(view["decision"]["adaptive_circuit"]["reason"],"arret_c_sans_ecriture_attribuee")

    def test_stop_reports_confirmed_readback_or_unverified_restoration(self):
        self.start_trial()
        self.restart(stop_c=True)
        self.tick(47)
        stop=self.actions[-1]
        self.assertEqual(stop["operation"],"stop")
        self.proof["zone_c_bridge"]={"gate":"b"*32,"state":"stopped","id":stop["id"],
                                     "restoration":"unverified"}
        view = self.tick(48)
        self.assertEqual(view["decision"]["adaptive_circuit"]["reason"],"arret_c_restitution_non_verifiee")
        self.assertEqual(self.house.data["phase"],"attention")
        self.assertEqual(len(self.actions),2)

    def test_requested_water_change_without_measured_response_is_rejected(self):
        self.start_trial()
        self.proof["zone_c_departure_temp"] = 52.
        for minute in range(47,137):
            self.tick(minute)
        self.assertEqual(self.house.data["reason"],"effet_eau_non_confirme")
        self.assertEqual([action["target"] for action in self.actions],[225,230])
