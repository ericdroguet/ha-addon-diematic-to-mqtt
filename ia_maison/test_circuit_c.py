import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import circuit_c
import house_control as h
from test_house_control import T, advance, cold, iso, put, snapshot

SCHEDULE = "schedule.diematic_c"
TOPIC = "heating/boiler/zoneC/verified/set"


class Response:
    def geturl(self):
        return h.ROOT + "/services/mqtt/publish"

    def getcode(self):
        return 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


class AdaptiveCircuitTest(unittest.TestCase):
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
        self.proof = self.rows[h.PROOF]["attributes"]
        self.proof.update(zone_c_day=23.,zone_c_night=23.,zone_c_auto=True,zone_c_owners={},
                          zone_c_command_topic=TOPIC,zone_c_target_temp=52.,boiler_target_temp=56.,boiler_temp=60.,
                          zone_c_max_departure=70.,boiler_max_temp=75.)

    def restart(self):
        self.house = h.Coordinator(self.path,self.backend,True,adaptive_c=self.config)

    def open(self, request, timeout):
        self.assertEqual(request.full_url,h.ROOT+"/services/mqtt/publish")
        data = json.loads(request.data)
        self.assertEqual((data["topic"],data["qos"],data["retain"]),(TOPIC,1,False))
        command = json.loads(data["payload"])
        record = json.loads(self.path.read_text())
        self.assertIn(record["phase"],("pending","returning"))
        self.assertEqual(command["id"],record["circuit_command"])
        self.assertEqual(abs(command["before"]-command["target"]),5)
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
        now = T+minute*60
        advance(self.rows,now)
        self.rows[h.WILO+"compteur_vie_module"]["state"] = str(22000+minute)
        if minute and minute%10==0:
            self.cycles.append({
                "start":now-600, "next_start":now, "context":self.cycle_context,
                "electric_ecs_context":"off","peak_complete":True,"wilo_settings_changed":False,
                "observed_means":{"outdoor":4.5},"on_s":240,"off_s":360,
                "boiler_stop_c":65.,"boiler_peak_c":67.,"fuel_coverage":1.,
                "fuel_l_observed":.2,"duration_s":600,
            })
        return self.house.step(self.rows,{},now,cycles=self.cycles)

    def start_trial(self):
        for minute in range(46):
            self.tick(minute)
        self.assertEqual(self.house.data["phase"],"pending")
        self.assertEqual(len(self.actions),1)
        self.apply_command()
        self.tick(46)
        self.assertEqual(self.house.data["phase"],"active")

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

    def test_night_selects_separate_register_and_configurable_floor(self):
        self.rows[SCHEDULE]["state"]="off"
        self.rows[h.HOUSE_STATE]["state"]="asleep"
        self.weather.update(sun=-30,ghi=0)
        self.start_trial()
        self.assertEqual(self.actions[0]["regime"],"night")
        self.assertEqual(self.rows[h.DAY]["state"],"23.0")
        for minute in range(47,137):
            self.tick(minute)
        self.assertEqual(self.house.data["circuit_c"]["night"]["value"],22.5)
        self.config = circuit_c.Settings(minimum=22.5,maximum=24,schedule=SCHEDULE)
        self.restart()
        for minute in range(137,184):
            self.tick(minute)
        self.assertEqual(len(self.actions),1)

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

    def test_cycles_with_ecs_do_not_validate_trial(self):
        self.start_trial()
        self.cycle_context = "mixed"
        for minute in range(47,137):
            self.tick(minute)
        self.assertEqual(self.house.data["phase"],"active")
        self.assertNotIn("circuit_c",self.house.data)
        for minute in range(137,226):
            self.tick(minute)
        self.assertEqual([command["target"] for command in self.actions],[225,230])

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
