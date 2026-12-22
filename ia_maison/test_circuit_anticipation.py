"""Integration with simulated devices only. Times and room profiles are synthetic."""
from copy import deepcopy
from datetime import datetime
from functools import partial
import unittest
from unittest.mock import patch, Mock

import circuit_anticipation as anticipation
import house_control as h
import pilot
import test_pilot
import weather_forecast
from test_house_control import iso


class Programme(unittest.TestCase):
    def test_midnight_and_dst(self):
        periods = {d:["00:00-09:00","19:30-24:00"] for d in h.DAYS}
        def change(local):
            now = datetime.fromisoformat(local).replace(tzinfo=h.PARIS).timestamp()
            return anticipation.next_change(periods,now,h.PARIS,h.DAYS,h.periods_for)
        self.assertEqual(change("2026-12-06T23:30"),("setback",570))
        self.assertEqual(change("2026-12-06T18:45"),("preheat",45))
        periods["sunday"]=["02:20-09:00"]
        self.assertIsNone(change("2026-10-25T01:45"))
        self.assertIsNone(change("2026-03-29T01:45"))
        periods["sunday"]=["xx"]
        self.assertIsNone(change("2026-12-06T18:45"))

    def test_weather_from_one_cache(self):
        now=3600*100
        hourly={str(now+i*3600):{"temp":10-i} for i in range(7)}
        row={"q":"ok","a":{"retrieved_at":now,"hourly":hourly}}
        clean={weather_forecast.ENTITY:row}
        def read():
            return anticipation.forecast_temperatures(clean,now)
        self.assertEqual(read(),[10,9,8,7,4])
        rooms={e:{"gap":.1} for e in h.DANFOSS}
        self.assertEqual(anticipation.weather_bias({"forecast_c":read()},0,rooms),1.5)
        self.assertEqual(anticipation.weather_bias({"forecast_c":read()},10,rooms),.735)
        row["a"]["retrieved_at"]=now-10801
        self.assertIsNone(read())
        self.assertEqual(anticipation.weather_bias({"forecast_c":read()},0,rooms),0)
        row["a"]["retrieved_at"]=now
        hourly.pop(str(now+21600))
        self.assertIsNone(read())

    def test_leaving_comfort_changes_only_the_score(self):
        now=datetime(2026,12,1,8,45,tzinfo=h.PARIS).timestamp()
        rooms={"x":{"target":21.5,"gap":.6}}
        attrs=dict(schedule={d:["06:00-09:00"] for d in h.DAYS},temperature=21.5,
                   at_home_setpoint=21.5,away_setpoint=19.)
        changes=anticipation.project(rooms,{"x":{"attributes":attrs}},now,h.PARIS,h.DAYS,h.periods_for)
        self.assertEqual(changes["x"]["kind"],"setback")
        self.assertEqual(rooms["x"],{"gap":.6,"forecast_gap":.34,"target":21.5})


class Control(unittest.TestCase):
    room="climate.chambre_monique"

    def setUp(self):
        self.x=x=test_pilot.Range("test_down_and_restart")
        self.addCleanup(x.doCleanups)
        with patch.object(pilot,"ContinuousPilot",pilot.AdaptivePilot):
            x.setUp()
        x.backend.write=Mock(return_value=None)
        self.house=x.house

    def incident(self):
        x=self.x
        eid=self.room
        row=x.rows[eid]
        row["attributes"].update(temperature=19.5,at_home_setpoint=19.,away_setpoint=19.,
            current_temperature=19.5,hvac_action="idle",regulation_state="Deadband")
        row["context"]=dict(id="ambient",user_id=None,parent_id=None)
        x.rows[h.DANFOSS[eid]]["last_updated"]=iso(x.origin-7200)
        order=dict(eid=eid,zone=eid,goal=19.,before=19.,want=19.5,end=x.origin-600,
                   slot_end=h.window(row["attributes"]["schedule"],x.origin))
        command=dict(order=order,sent_at=x.origin-1800,confirmed_at=x.origin-1796,
                     confirmed_update=x.origin-1799,owned={eid:"a"},receipt={eid:"a"})
        entry=dict(command=command,opened_at=x.origin-580,dispatch="contexte_recu",
                   recorder_reason="changement_thermostat_non_thermique",reason="historique_danfoss_non_probant")
        self.house.store(danfoss_incidents={eid:entry})
        self.assertTrue(h.validated_record(self.house.data))
        return row

    def tick(self,n):
        self.x.tick(n)
        self.assertIsNone(self.house.error)
        return self.house.last["adaptive_circuit"]

    def test_another_room_can_receive_local_correction(self):
        self.incident()
        self.x.rows["climate.sdb_valeric"]["attributes"].update(current_temperature=21.1,hvac_action="heating")
        for m in range(16):
            self.tick(m)
            if self.x.backend.write.called:
                break
        self.x.backend.write.assert_called_once_with("climate.sdb_valeric",22.,21.5)
        self.assertEqual(self.x.actions,[])

    def test_secondary_thermostat_can_cycle_and_remain_under_observation(self):
        row=self.incident()
        for minute in range(16):
            if minute==7:
                row["attributes"].update(current_temperature=19.4,hvac_action="heating",regulation_state="Heating")
            status=self.tick(minute)
            self.assertEqual(status["isolated_rooms"],[self.room])
            self.assertEqual(status.get("demand_count",0),0)
        self.assertEqual([a["target"] for a in self.x.actions],[225])
        self.assertEqual(self.house.data["order"]["goals"][self.room],19.)
        self.x.apply_command()
        self.tick(16)
        self.assertEqual(self.house.data["phase"],"active")
        row["attributes"]["current_temperature"]=18.6
        self.tick(17)
        self.assertEqual([a["target"] for a in self.x.actions],[225,230])
        self.x.backend.write.assert_not_called()

    def test_manual_uncertain_or_cold_is_never_an_owned_override(self):
        row=self.incident()
        incident=self.house.data["danfoss_incidents"][self.room]
        def check():
            self.assertEqual(self.house.monitored_boosts(self.x.rows,self.x.origin),set())
        for field,value in (("current_temperature",18.9),("temperature",20),("restored",True),
                            ("room_state","Away"),("regulation_state","unknown")):
            with patch.dict(row["attributes"],{field:value}):
                check()
        with patch.dict(row["context"],user_id="manual"):
            check()
        with patch.dict(incident["command"],confirmed_at=None):
            check()
        with patch.dict(incident,dispatch="uncertain"):
            check()
        with patch.dict(self.x.rows[h.DANFOSS[self.room]],state="manual"):
            check()
        with patch.dict(row,last_reported=iso(self.x.origin-900)):
            check()
        row["attributes"]["temperature"]=20.
        for minute in range(17):
            status=self.tick(minute)
        self.assertEqual(status["reason"],"incident_danfoss_en_cours")
        self.assertFalse(self.x.actions)
        self.x.backend.write.assert_not_called()

    def test_natural_resolution_does_not_repeat_a_write(self):
        row=self.incident()
        self.tick(0)
        row["attributes"]["temperature"]=19.
        row["last_updated"]=iso(self.x.origin+50)
        self.tick(1)
        self.assertFalse(self.house.unresolved_incidents())
        self.assertEqual(self.house.data["danfoss_incidents"][self.room]["resolution"],
                         "consigne_initiale_deja_retablie")
        self.x.backend.write.assert_not_called()

    def test_upcoming_comfort_defers_lowering_without_writing_a_room(self):
        room=self.x.rows["climate.bureau"]["attributes"]
        room.update(temperature=19.,at_home_setpoint=21.5,away_setpoint=19.,current_temperature=19.5,
                    schedule={d:["13:00-20:00"] for d in h.DAYS})
        for minute in range(17):
            status=self.tick(minute)
        self.assertEqual(status["schedule_projection"]["climate.bureau"]["kind"],"preheat")
        self.assertEqual(status["preheat"],["climate.bureau"])
        self.assertEqual(self.x.actions,[])
        self.x.backend.write.assert_not_called()

    def test_changed_state_on_reread_prevents_command(self):
        self.incident()
        for m in range(15):
            self.tick(m)
        alternate=deepcopy(self.x.rows)
        alternate[self.room]["attributes"]["temperature"]=20.
        with patch.object(self.house,"step",partial(self.house.step,reread=lambda:alternate)):
            self.tick(15)
        self.assertEqual(self.x.actions,[])
        self.x.backend.write.assert_not_called()

    def test_next_poll_boost_receipt_does_not_reverse_retained_c(self):
        from test_house_control import Fake, cold
        x=self.x
        backend=Fake()
        x.backend.write=backend.write
        x.backend.read_confirmation=backend.read_confirmation
        for m in range(107):
            self.tick(m)
            if x.pending:
                x.apply_command()
        self.assertIn("retained_comfort",self.house.data["circuit_c"]["day"])
        eid="climate.bureau"
        cold(x.rows,eid,21.2)
        for m in range(107,112):
            self.tick(m)
        self.assertEqual(self.house.data["phase"],"pending")
        backend.apply(x.rows,x.origin+111*60+2)
        self.tick(112)
        self.assertEqual(self.house.data["phase"],"active")
        self.assertNotIn("return_reason",self.house.data["circuit_c"]["day"]["retained_comfort"])
        x.rows[eid]["attributes"].update(current_temperature=21.5,hvac_action="idle")
        self.tick(113)
        self.assertEqual(self.house.data["phase"],"returning")
        backend.apply(x.rows,x.origin+113*60+2)
        self.tick(114)
        self.tick(115)
        self.assertEqual(self.house.data["phase"],"idle")
        self.assertEqual([a["target"] for a in x.actions],[225])
        self.assertEqual(backend.actions,[(eid,22.,21.5),(eid,21.5,21.5)])

    def test_solar_gap_does_not_prevent_thermal_control_or_claim_savings(self):
        self.x.weather={"ghi":None,"sun":15,"outside_30m":None}
        for m in range(107):
            self.tick(m)
            if self.x.pending:
                self.x.apply_command()
        self.assertEqual([a["target"] for a in self.x.actions],[225])
        record=self.house.data["circuit_c"]["day"]["validated"]
        self.assertEqual((record["energy"],record["comparison_reason"]),("non_concluant","ensoleillement_inconnu"))

    def test_completed_step_requires_a_new_trend(self):
        with patch("circuit_c.energy_verdict",return_value="baisse_estimee"):
            for m in range(121):
                for eid in ("climate.cuisine_2","climate.sejour"):
                    self.x.rows[eid]["attributes"].update(
                        current_temperature=20.8 if m<30 else 21.1,hvac_action="heating")
                status=self.tick(m)
                if self.x.pending:
                    self.x.apply_command()
                if m==106:
                    self.assertEqual(self.house.data["phase"],"idle")
                if m==107:
                    self.assertEqual(status["reference_valid_s"],60)
                if m>=15:
                    self.assertEqual([a["target"] for a in self.x.actions],[235])
            self.tick(121)
            self.assertEqual([a["target"] for a in self.x.actions],[235,240])

    def test_missing_after_cycles_dont_lock_out_other_rooms(self):
        # Provide a reference but no comparable after-cycles on this bench.
        with patch("circuit_energy_pairs.pack_reference",return_value=[{}, {}, {}]):
            for m in range(107):
                self.tick(m)
                if self.x.pending:
                    self.x.apply_command()
        self.assertEqual(self.house.data["phase"],"idle")
        record=self.house.data["circuit_c"]["day"]
        self.assertEqual(record["attempts"][-1]["outcome"],"provisoire")
        self.house.end_circuit_comparison(record,record["validated"],self.x.origin+107*60,
                                          "conditions_de_comparaison_modifiees")
        record=self.house.data["circuit_c"]["day"]
        self.assertEqual(record["attempts"][-1]["outcome"],"non_concluant")
        self.assertEqual(record["validated"]["energy"],"non_concluant")
