
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import app
from stability import RecoveryGuard


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.guard = RecoveryGuard()

    def gate(self, t, dep, target=25, day=22, night=22):
        self.guard.observe(t, dep)
        return self.guard.gate(t, dep, target, day, night)[0]

    def test_normal_cool_rise_unchanged(self):
        self.assertEqual(self.gate(10, 55), 25)

    def test_near_limit_only_half_step_and_minimum_interval(self):
        self.assertEqual(self.gate(0, 57), 22.5)
        self.guard.committed(0, 22, 22.5)
        self.assertIsNone(self.gate(299, 57.8))
        self.assertEqual(self.gate(300, 57.8), 22.5)

    def test_warm_hysteresis_permits_reduction_only(self):
        self.assertIsNone(self.gate(0, 58))
        self.assertIsNone(self.gate(20, 57))
        self.assertEqual(self.gate(30, 57, target=21), 21)
        self.assertEqual(self.gate(40, 56.5), 25)

    def test_warm_blocks_write_that_only_raises_night(self):
        self.assertIsNone(self.gate(0, 58.2, target=22, day=22, night=19))

    def test_trip_resets_cool_clock_on_rebound(self):
        self.guard.trip()
        self.assertIsNone(self.gate(60, 55))
        self.assertIsNone(self.gate(359, 55))
        self.assertIsNone(self.gate(360, 57))
        self.assertIsNone(self.gate(400, 55))
        self.assertIsNone(self.gate(699, 55))
        self.assertEqual(self.gate(700, 55), 22.5)

    def test_recovery_hold_and_fifteen_minute_window(self):
        self.guard.trip()
        self.assertIsNone(self.gate(0, 55))
        self.assertEqual(self.gate(300, 55), 22.5)
        self.guard.committed(300, 22, 22.5)
        self.assertIsNone(self.gate(301, 55, day=22.5, night=22.5))
        self.assertEqual(self.gate(600, 55, day=22.5, night=22.5), 23)
        self.assertEqual(self.gate(1200, 55), 25)

    def test_non_grid_manual_value_never_adds_more_than_half(self):
        self.assertEqual(self.gate(0, 57.2, day=22.3), 22.5)


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.clock = 100.0
        self.values = {app.ZONE_DAY: '22', app.ZONE_NIGHT: '22',
                       app.ZONE_MODE: 'AUTO', app.ZONE_DEPARTURE: '59',
                       app.OUTDOOR: '4'}
        self.writes = []
        demand = SimpleNamespace(valid=12, gaps=[('cuisine', 1.4)], actual_max_gap=1.4,
                                 actual_rooms={}, count=2, preheat_rooms=[], setback_rooms=[],
                                 max_gap=1.4, priority='cuisine', schedule_enabled=False)
        opts = dict(automatic_control=True, dry_run=False, manual_day=21.0, manual_night=19.0,
                    weather_anticipation=False, weather_max_boost=1.5, thermal_correction=False,
                    room_influence=1.5, maximum_virtual=25.0, minimum_virtual=19.0,
                    max_rise_per_write=1.0, max_drop_per_write=2.0, write_interval_seconds=120)
        def write(entity, value):
            self.writes.append((entity, value))
            self.values[entity] = str(value)
        self.enterContext(patch.object(app, 'collect', return_value=demand))
        self.enterContext(patch.object(app, 'state', side_effect=lambda e: {'state': self.values[e]}))
        self.enterContext(patch.object(app, 'call_number', side_effect=write))
        self.enterContext(patch.object(app, 'mqtt_publish'))
        self.enterContext(patch.object(app, 'live_setting', side_effect=lambda e, value, low, high: value))
        self.enterContext(patch.object(app, 'persistent_index', return_value=0.0))
        self.enterContext(patch.object(app, 'decide', return_value=25.0))
        self.enterContext(patch.object(app.time, 'monotonic', side_effect=lambda: self.clock))
        c = self.c = app.Controller(opts, SimpleNamespace(snapshot=None))
        self.enterContext(patch.object(c, 'save_memory'))
        self.enterContext(patch.object(c.stabilizer, 'publish'))
        self.enterContext(patch.object(c.stabilizer, 'observe'))
        self.enterContext(patch('builtins.open', side_effect=OSError('test: no writes to recorder')))
        self.enterContext(patch.object(c.stats, 'observe'))

    def cycle(self, t, dep):
        self.clock = float(t)
        self.values[app.ZONE_DEPARTURE] = str(dep)
        self.c.cycle()

    def test_59_blocks_even_urgent_stabilizer_path(self):
        self.cycle(100, 59)
        self.assertEqual(self.writes, [])
        self.assertEqual(self.c.stabilizer.status, 'protection départ: maintien')

    def test_above_60_restores_immediately_then_recovers_slowly(self):
        self.c.touched = True
        self.cycle(100, 60.1)
        self.assertEqual(self.writes, [(app.ZONE_DAY, 21), (app.ZONE_NIGHT, 19)])
        self.assertEqual(self.c.stabilizer.status, 'pause sécurité')
        self.writes.clear()
        for t in (160, 220, 280, 340, 400):
            self.cycle(t, 55)
        self.assertEqual(self.writes, [])
        self.cycle(460, 55)
        self.assertEqual(self.writes, [(app.ZONE_DAY, 21.5), (app.ZONE_NIGHT, 21.5)])
        self.writes.clear()
        self.cycle(580, 55)
        self.assertEqual(self.writes, [])

    def test_unavailable_sensor_does_not_leave_control_active(self):
        self.c.touched = True
        self.cycle(100, 'unavailable')
        self.assertEqual(self.writes, [(app.ZONE_DAY, 21), (app.ZONE_NIGHT, 19)])
        self.assertEqual(self.c.stabilizer.status, 'pause sécurité')

    def test_observation_mode_never_commands_from_cold_start(self):
        self.c.opts['dry_run'] = True
        self.cycle(100, 55)
        self.assertEqual(self.writes, [])


if __name__ == '__main__':
    unittest.main()

