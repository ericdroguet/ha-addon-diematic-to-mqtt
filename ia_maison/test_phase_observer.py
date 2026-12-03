import json
import threading
import unittest
from urllib.request import urlopen
import app
from phase_observer import PhaseObserver, phase_input

EID="climate.cuisine_2"
P="sensor.wilo_circuit_c_"
D="sensor.shellyplusuni_c88a7beb1558_temperature_2"
R="sensor.shellyplusuni_c88a7beb1558_temperature"
PUMP="binary_sensor.zone_c_pump"
T=1796287943

def row(v,age,**kw):
    return {"s":v,"q":"ok","age":age,**kw}

def fixture():
    rows={D:row(63.69,11),R:row(58.19,12),
          P+"debit_estime":row(2.7,14),P+"compteur_vie_module":row(500,17),
          PUMP:row("on",16,freshness_source="modbus_confirmed"),
          EID:row("auto",7,a=dict(current_temperature=20.8,temperature=23.,at_home_setpoint=21.5,
                                    away_setpoint=19.,room_state="Normal",hvac_action="heating",
                                    schedule={v:["00:00-24:00"] for v in app.inertia.DAYS})),
          app.inertia.MODE:row("schedule",10),app.inertia.STATE:row("at_home",11)}
    hs=dict(pump=1,supply=63.69,**{"return":58.19},flow=2.7,kw=17.271,heartbeat_confirmed=True,ecs=0)
    return rows,hs

class ObserverTest(unittest.TestCase):
    def test_modbus_and_wilo_gate(self):
        rows,hs=fixture()
        p=phase_input(T,rows,EID,{},hs)
        self.assertEqual(p["circuit_age_s"],17)
        self.assertEqual(p["policy_target_c"],21.5)
        rows[PUMP]["freshness_source"]="newer_ha_report"
        self.assertIsNone(phase_input(T,rows,EID,{},hs)["circuit_age_s"])
        self.assertIsNone(phase_input(T,rows,EID,{},hs)["pump_on"])

    def test_unconfirmed_wilo(self):
        rows,hs=fixture()
        hs["heartbeat_confirmed"]=False
        d=PhaseObserver().step(T,rows,{EID:{"manual_emitters":1}},hs)["rooms"][EID]
        self.assertEqual(d["circuit_availability"],"unknown")
        self.assertIsNone(d["circuit_kw_estimated"])
        self.assertFalse(any(d["training_eligible"].values()))

    def test_discontinuous_time_clears_room(self):
        rows,hs=fixture()
        observer=PhaseObserver()
        for i in range(10):
            observer.step(T+i*60,rows,{EID:{}},hs)
        d=observer.step(T+1200,rows,{EID:{}},hs)["rooms"][EID]
        self.assertEqual(d["sample_count"],1)
        self.assertIsNone(d["room_kw"])
        observer.reset()
        self.assertEqual(observer.windows,{})

    def test_actual_http_handler(self):
        rows,hs=fixture()
        self.assertEqual(app.APP_VERSION,"0.2.3-codex.1")
        result=PhaseObserver().step(T,rows,{EID:{}},hs)
        with app.LOCK:
            before=app.STATUS.copy()
        app.update_status(thermal_phases=result)
        server=app.ThreadingHTTPServer(("127.0.0.1",0),app.Handler)
        t=threading.Thread(target=server.serve_forever,daemon=True)
        t.start()
        try:
            url=f"http://127.0.0.1:{server.server_port}/api/status/thermal_phases"
            with urlopen(url,timeout=3) as stream:
                report=json.load(stream)
            self.assertFalse(report["control"])
            self.assertFalse(report["deployable"])
            self.assertAlmostEqual(report["rooms"][EID]["circuit_kw_estimated"],17.271,places=3)
            self.assertIsNone(report["rooms"][EID]["room_kw"])
            self.assertEqual(report["rooms"][EID]["local_emitter_evidence"],"unknown")
        finally:
            server.shutdown()
            server.server_close()
            t.join(timeout=3)
            with app.LOCK:
                app.STATUS.clear()
                app.STATUS.update(before)

if __name__=="__main__":
    unittest.main()
