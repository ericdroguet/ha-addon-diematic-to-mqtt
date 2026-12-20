import json
import threading
import unittest
from unittest.mock import patch
from urllib.request import urlopen
import app
import phase_observer
from phase_observer import PhaseObserver, phase_input

EID = "climate.fixture_phase_room"
PUMP = "binary_sensor.fixture_phase_pump"
SUPPLY = "sensor.fixture_phase_supply"
RETURN = "sensor.fixture_phase_return"
FLOW = "sensor.fixture_phase_flow"
HEARTBEAT = "sensor.fixture_phase_heartbeat"
MODE = "select.fixture_phase_mode"
STATE = "select.fixture_phase_state"
T = 946728000  # 2000-01-01 12:00 UTC


def row(value, age, **attrs):
    return {"s": value, "q": "ok", "age": age, **attrs}


def fixture():
    rows = {
        SUPPLY: row(50.0, 2),
        RETURN: row(45.0, 4),
        FLOW: row(2.0, 6),
        HEARTBEAT: row(1, 10),
        PUMP: row("on", 8, freshness_source="modbus_confirmed"),
        EID: row("auto", 1, a=dict(current_temperature=18.0, temperature=22.0,
                                   at_home_setpoint=20.0, away_setpoint=16.0,
                                   room_state="Normal", hvac_action="heating",
                                   schedule={day: ["10:00-14:00"] for day in app.inertia.DAYS})),
        MODE: row("schedule", 2),
        STATE: row("at_home", 2),
    }
    summary = {"pump": 1, "supply": 50.0, "return": 45.0, "flow": 2.0,
               "kw": 11.63, "heartbeat_confirmed": True, "ecs": 0}
    return rows, summary


class ObserverTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.multiple(phase_observer, _PUMP=PUMP,
                                         _CIRCUIT=(SUPPLY, RETURN, FLOW, HEARTBEAT)))
        self.enterContext(patch.multiple(phase_observer.inertia, MODE=MODE, STATE=STATE))

    def test_modbus_and_wilo_gate(self):
        rows,hs=fixture()
        p=phase_input(T,rows,EID,{},hs)
        self.assertEqual(p["circuit_age_s"],10)
        self.assertEqual(p["policy_target_c"],20.0)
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
        self.assertEqual(app.APP_VERSION,"0.2.4.15-pilot.3")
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
            self.assertAlmostEqual(report["rooms"][EID]["circuit_kw_estimated"],11.630,places=3)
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
