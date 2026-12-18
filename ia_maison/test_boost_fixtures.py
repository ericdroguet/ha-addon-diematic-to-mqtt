"""Laboratory entity registry and HA states for the local boost replays."""
import datetime as dt
from unittest.mock import patch

import active_control
import app
import circuit_c
import house_control as h
import hydraulic
import inertia
import test_circuit_c as circuit_tests
import wilo_flow_proof
from test_house_control import Fake, advance, cold, iso, put_flow_proof
from test_house_control import put as _state


T = dt.datetime(2040, 2, 6, 12, tzinfo=h.PARIS).timestamp()
ROOM_A, ROOM_B, ROOM_C, ROOM_D, ROOM_E = (
    f"climate.lab_room_{letter}" for letter in "abcde"
)
CIRCUIT_MODE = "select.lab_circuit_mode"
FLOW_SUPPLY = "sensor.lab_supply"
FLOW_RETURN = "sensor.lab_return"
WEATHER = "weather.lab_station"
_SCHEDULE = "schedule.lab_circuit"
_WILO = "sensor.lab_pump_"
_FLOW = _WILO + "debit_estime"
_FLOW_PROOF = "sensor.lab_flow_acquisition"
_PROOF = "sensor.lab_bridge_read"
_DAY, _NIGHT = "number.lab_day", "number.lab_night"
_HOUSE_MODE, _HOUSE_STATE = "select.lab_program", "sensor.lab_occupancy"
_LEAD, _FOLLOWER = "climate.lab_pair_lead", "climate.lab_pair_follower"


# Some readers still address hardware directly. Resolve only their published
# bindings in memory. Iteration, JSON and HA rows contain laboratory IDs.
_READ_BINDINGS = {
    hydraulic.D: FLOW_SUPPLY, hydraulic.R: FLOW_RETURN, active_control.MODE: CIRCUIT_MODE,
    **{eid: WEATHER for eid in app.replay_entity_ids({}) if eid.startswith("weather.")},
}


class LabStates(dict):
    def __getitem__(self, key):
        return super().__getitem__(_READ_BINDINGS.get(key, key))

    def get(self, key, default=None):
        return super().get(_READ_BINDINGS.get(key, key), default)

    def __contains__(self, key):
        return super().__contains__(_READ_BINDINGS.get(key, key))


def use_synthetic_entities(testcase):
    """Rebind lookup tables, including aliases imported by value, until test cleanup."""
    rooms = {f"climate.lab_room_{letter}": f"select.lab_program_{letter}" for letter in "abcde"}
    settings = frozenset((_DAY, _NIGHT))
    registry = {
        "DANFOSS": rooms, "SALON": ROOM_D, "SALON_PROBE": "sensor.lab_room_d_temperature",
        "EVE": "climate.lab_pair", "LEAD": _LEAD, "FOLLOWER": _FOLLOWER,
        "EVE_PLAN": "schedule.lab_pair", "EVE_ABSENT": "input_boolean.lab_away",
        "EVE_COMFORT": "input_number.lab_comfort", "EVE_AUTOMATION": "automation.lab_schedule",
        "DAY": _DAY, "NIGHT": _NIGHT, "CIRCUIT_SETTINGS": settings,
        "KEYS": frozenset((*rooms, _LEAD, *settings)),
        "HOUSE_MODE": _HOUSE_MODE, "HOUSE_STATE": _HOUSE_STATE,
        "PROOF": _PROOF, "WILO": _WILO, "FLOW": _FLOW, "FLOW_PROOF": _FLOW_PROOF,
        "DEPART": "sensor.lab_bridge_supply", "FUEL_TOTAL": "sensor.lab_energy",
    }
    testcase.enterContext(patch.multiple(h, **registry))
    testcase.enterContext(patch.multiple(circuit_c, DAY=_DAY, NIGHT=_NIGHT,
                                         REGISTERS={"day": _DAY, "night": _NIGHT}))
    testcase.enterContext(patch.multiple(wilo_flow_proof, FLOW=_FLOW, FLOW_PROOF=_FLOW_PROOF))
    testcase.enterContext(patch.multiple(hydraulic, P=_WILO, D=FLOW_SUPPLY, R=FLOW_RETURN))
    testcase.enterContext(patch.multiple(inertia, WX="sensor.lab_forecast",
                                         MODE=_HOUSE_MODE, STATE=_HOUSE_STATE))
    testcase.enterContext(patch.object(app, "DIEMATIC_PROOF", _PROOF))

    # app.main rebuilds raw and normalized dicts from the simulated REST rows.
    # Restore the fixture's read aliases at these two data boundaries.
    clean = app.clean
    step = h.Coordinator.step
    zones = h.zone_data

    def clean_lab(raw, now):
        return LabStates(clean(raw, now))

    def step_lab(coordinator, rows, normalized, now, reread=None, *, cycles=()):
        read_again = (lambda: LabStates(reread())) if reread is not None else None
        return step(coordinator, LabStates(rows), LabStates(normalized), now, read_again, cycles=cycles)

    def zones_lab(rows, now, **kwargs):
        available, rejected = zones(rows, now, **kwargs)
        # The exclusion for a retired head has no register. Translate its
        # display key only, leaving the actual rejection and decision intact.
        rejected = {
            ("climate.lab_retired" if reason == "ancien_thermostat_remplace_par_eve_a_ne_pas_commander" else eid): reason
            for eid, reason in rejected.items()
        }
        return available, rejected

    testcase.enterContext(patch.object(app, "clean", clean_lab))
    testcase.enterContext(patch.object(h.Coordinator, "step", step_lab))
    testcase.enterContext(patch.object(h, "zone_data", zones_lab))


def put(rows, eid, state, t=T, context=None, **attrs):
    _state(rows, eid, state, t, context, **attrs)


def snapshot(t=T):
    """Build from laboratory devices only; do not import a site snapshot."""
    rows = LabStates()
    put(rows, _HOUSE_MODE, "schedule", t)
    put(rows, _HOUSE_STATE, "at_home", t)
    put(rows, CIRCUIT_MODE, "AUTO", t)
    put(rows, _DAY, 23., t)
    put(rows, _PROOF, t, t, read_at=t, hot_water_pump="off", zone_c_pump="on",
        zone_c_departure_temp=52., ext_temp=4.5)
    for field, value in {
        "debit_estime": 2.4, "code_defaut_wilo": 0, "erreurs_consecutives": 0,
        "puissance_electrique": 37, "mode_regulation_brut": 4, "consigne_bus_relative": 64.5,
        "compteur_vie_module": 22000,
    }.items():
        put(rows, _WILO + field, value, t)
    put(rows, FLOW_SUPPLY, 52., t)
    put(rows, FLOW_RETURN, 46., t)
    for room in (ROOM_A, ROOM_B, ROOM_C, ROOM_D, ROOM_E):
        put(rows, room, "auto", t, temperature=21.5, at_home_setpoint=21.5,
            current_temperature=21.8, room_state="Normal", hvac_action="idle",
            schedule={day: ["06:00-22:00"] for day in h.DAYS})
        put(rows, h.DANFOSS[room], "schedule", t)
    return rows


def add_paired_room(rows, t=T, temp=20.0):
    for eid in (h.EVE, _LEAD, _FOLLOWER):
        put(rows, eid, "heat", t, temperature=21.5, current_temperature=temp, hvac_action="heating")
    put(rows, h.EVE_PLAN, "off", t, next_event=iso(t + 7200))
    put(rows, h.EVE_AUTOMATION, "on", t)
    put(rows, h.EVE_ABSENT, "off", t)
    put(rows, h.EVE_COMFORT, 21.5, t)


class CircuitFixture(circuit_tests.CircuitFixture):
    """Reuse the circuit harness and transport checks with the laboratory registry."""

    def setUp(self):
        use_synthetic_entities(self)
        self.enterContext(patch.multiple(circuit_tests, snapshot=snapshot, T=T, put=put,
                                         SCHEDULE=_SCHEDULE, TOPIC="lab/plant/zoneC/verified/set"))
        super().setUp()
