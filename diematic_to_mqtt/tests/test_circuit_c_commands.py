import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from circuit_c_commands import CircuitCommands


class Bus:
    def __init__(self):
        self.registers = {35:230,36:230,37:150,38:4,427:0,428:32}
        self.writes = []
        self.ack = True

    def masterReadAnalog(self, panel, address, count, timeout):
        return {key:self.registers[key] for key in range(address,address+count)}

    def masterWriteAnalog(self, panel, address, data):
        self.writes.append((address,data[0]))
        if self.ack:
            self.registers[address] = data[0]
        return self.ack


class CircuitCommandsTest(unittest.TestCase):
    def setUp(self):
        self.bridge = CircuitCommands()
        self.bus = Bus()
        self.now = 1_800_000_000
        clock = patch("circuit_c_commands.time.time",return_value=self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def enqueue(self, retained=False, **changes):
        request = {"id":"a"*32,"regime":"day","before":230,"target":225,
                   "owner":None,"gate":self.bridge.gate,"expires":self.now+80,**changes}
        self.bridge.enqueue(json.dumps(request).encode(),retained,self.now)
    def send(self, **changes):
        self.enqueue(**changes)
        return self.bridge.apply(self.bus,10,self.now)

    def test_reads_back_physical_command_and_refuses_duplicate(self):
        self.assertTrue(self.send())
        self.assertEqual(self.bridge.verify(self.bus.registers),{"day":"a"*32})
        self.assertFalse(self.send())
        self.assertEqual(self.bus.writes,[(35,225)])

    def test_compares_mode_pumps_baseline_and_owner(self):
        for register,value in ((38,8),(38,2),(427,32),(428,0),(35,235)):
            with self.subTest(register=register):
                self.bus.registers[register] = value
                self.assertFalse(self.send(id=f"{register:032x}"))
                self.bus = Bus()
        self.assertFalse(self.send(owner="b"*32))
        self.assertEqual(self.bus.writes,[])

    def test_requires_ack_and_retires_ownership_after_external_setpoint(self):
        self.bus.ack = False
        self.assertTrue(self.send())
        self.assertEqual(self.bridge.verify(self.bus.registers),{})
        self.bus.ack = True
        self.assertTrue(self.send(id="b"*32))
        self.bus.registers[35] = 220
        self.assertEqual(self.bridge.verify(self.bus.registers),{})
        self.bus.registers[35] = 225
        self.assertFalse(self.send(id="c"*32,before=225,target=230,owner="b"*32))

    def test_manual_mqtt_write_revokes_even_same_setting(self):
        self.assertTrue(self.send())
        self.bridge.forget("day")
        self.assertFalse(self.send(id="b"*32,before=225,target=230,owner="a"*32))
        self.assertEqual(self.bus.writes,[(35,225)])

    def test_rejects_retained_expired_out_of_envelope_and_large_steps(self):
        self.assertFalse(self.send(retained=True))
        self.assertFalse(self.send(expires=self.now))
        self.assertFalse(self.send(target=220))
        self.assertFalse(self.send(before=190,target=185))
        self.assertFalse(self.send(regime=["day"]))
        self.assertEqual(self.bus.writes,[])

    def test_operator_stop_cancels_pending_and_fences_old_messages(self):
        original_gate = self.bridge.gate
        self.enqueue()
        self.enqueue(id="b"*32,operation="stop")
        self.assertTrue(self.bridge.apply(self.bus,10,self.now))
        owners, state = self.bridge.evidence(self.bus.registers)
        self.assertEqual(owners,{})
        self.assertEqual(state["state"],"stopped")
        self.assertEqual(state["restoration"],"no_owned_write")
        self.assertFalse(self.send(id="c"*32,gate=original_gate))
        self.assertFalse(self.send(id="d"*32))
        self.assertEqual(self.bus.writes,[])

    def test_stop_after_write_waits_for_ecs_and_confirms_reloaded_baseline(self):
        self.assertTrue(self.send())
        self.assertTrue(self.send(id="b"*32,before=225,target=220,owner="a"*32))
        self.bus.registers[427] = 32
        self.assertFalse(self.send(id="c"*32,operation="stop"))
        self.assertEqual(self.bridge.evidence(self.bus.registers)[1]["state"],"stopping")
        self.bus.registers[427] = 0
        self.assertTrue(self.bridge.apply(self.bus,10,self.now))
        self.assertEqual(self.bus.writes,[(35,225),(35,220),(35,230)])
        owners, state = self.bridge.evidence(self.bus.registers)
        self.assertEqual(owners,{})
        self.assertEqual(state["restoration"],"confirmed")
        self.assertEqual(state["value"],230)

    def test_stop_with_missing_day_read_waits_and_preserves_manual_setting(self):
        for manual in (False, True):
            with self.subTest(manual=manual):
                self.bridge = CircuitCommands()
                self.bus = Bus()
                self.assertTrue(self.send())
                self.enqueue(id="b"*32, before=225, target=220, owner="a"*32)
                if manual:
                    self.bus.registers[35] = 215
                read = self.bus.masterReadAnalog

                def partial_read(panel, address, count, timeout):
                    values = read(panel, address, count, timeout)
                    values.pop(35, None)
                    return values

                with patch.object(self.bus, "masterReadAnalog", side_effect=partial_read):
                    self.assertFalse(self.send(id="c"*32, operation="stop"))
                    self.assertIsNone(self.bridge.pending)
                    if not manual:
                        self.assertTrue(self.bridge.apply(self.bus, 10, self.now + 80))
                if manual:
                    self.assertTrue(self.bridge.apply(self.bus, 10, self.now + 1))
                    self.assertEqual(self.bus.registers[35], 215)
                state = self.bridge.evidence(self.bus.registers)[1]
                self.assertEqual((state["state"], state["restoration"]), ("stopped", "unverified"))
                self.assertEqual(self.bus.writes, [(35, 225)])

    def test_stop_preserves_manual_change_and_uncertain_writes(self):
        for manual in (True,False):
            with self.subTest(manual=manual):
                self.bridge = CircuitCommands()
                self.bus = Bus()
                self.bus.ack = manual
                self.assertTrue(self.send())
                if manual:
                    self.bus.registers[35] = 215
                self.assertTrue(self.send(id="b"*32,operation="stop"))
                self.assertEqual(self.bridge.evidence(self.bus.registers)[1]["restoration"],"unverified")
                self.assertEqual(self.bus.writes,[(35,225)])

    def test_rearm_after_stop_verifies_observed_value_and_assigns_no_owner(self):
        self.assertTrue(self.send(operation="stop"))
        self.bridge.evidence(self.bus.registers)
        stopped_gate = self.bridge.gate
        self.assertFalse(self.send(id="b"*32,operation="rearm",before=225))
        self.assertTrue(self.send(id="c"*32,operation="rearm",before=230))
        owners, state = self.bridge.evidence(self.bus.registers)
        self.assertEqual(owners,{})
        self.assertNotEqual(state["gate"],stopped_gate)
        self.assertEqual(state["id"],"c"*32)
        self.assertEqual(state["state"],"ready")
        self.assertEqual(self.bus.writes,[])
