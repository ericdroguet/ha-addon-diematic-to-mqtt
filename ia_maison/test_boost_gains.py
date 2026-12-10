import unittest
from unittest.mock import patch

import app
from test_boost_fixtures import LabStates, ROOM_A, ROOM_B, T, WEATHER, put, use_synthetic_entities


class RoomGainsTest(unittest.TestCase):
    def setUp(self):
        use_synthetic_entities(self)
        self.ac = "climate.lab_heat_pump"
        self.cover = "cover.lab_blind"
        self.rows = LabStates()
        put(self.rows, self.ac, "off", T)
        put(self.rows, self.cover, "open", T, current_position=90)
        put(self.rows, "sun.sun", "above_horizon", T, elevation=30, azimuth=180)
        put(self.rows, WEATHER, "sunny", T, cloud_coverage=10)
        profile = {"air_conditioners":[self.ac], "solar_surfaces":[{"cover":self.cover, "azimuth":180, "tilt":75}]}
        local = patch.object(app, "PROFILES", {"rooms": {ROOM_A: profile}})
        local.start()
        self.addCleanup(local.stop)
        self.initial = app.clean(self.rows.values(), T)

    def gain(self):
        return app.room_boost_gains(ROOM_A, self.initial, T, self.rows)

    def test_ac_and_moving_cover_at_final_read(self):
        issue, signature = self.gain()
        self.assertFalse(issue)
        put(self.rows, self.ac, "cool", T, hvac_action="cooling")
        self.assertTrue(self.gain()[0])
        put(self.rows, self.ac, "off", T)
        put(self.rows, self.cover, "closing", T, current_position=90)
        self.assertTrue(self.gain()[0])
        put(self.rows, self.cover, "closed", T, current_position=0)
        issue, changed = self.gain()
        self.assertFalse(issue)
        self.assertNotEqual(signature, changed)

    def test_mapped_but_unavailable_ac_or_solar_blocks_the_comparison(self):
        put(self.rows, self.ac, "off", T-3600)
        self.assertTrue(self.gain()[0])
        put(self.rows, self.ac, "off", T)
        self.rows.pop("sun.sun")
        self.assertTrue(self.gain()[0])
        self.assertFalse(app.room_boost_gains(ROOM_B, {}, T, self.rows)[0])

    def test_future_and_contradictory_states_block_the_comparison(self):
        for state, offset, action in (("off", 0, "heating"), ("off", 0, "drying"), ("off", 45, "idle")):
            with self.subTest(state=state, offset=offset, action=action):
                put(self.rows, self.ac, state, T+offset, hvac_action=action)
                self.assertTrue(self.gain()[0])

    def test_invalid_profiles_do_not_count_as_absence_of_known_gains(self):
        with patch.object(app, "PROFILES", None):
            self.assertTrue(self.gain()[0])
