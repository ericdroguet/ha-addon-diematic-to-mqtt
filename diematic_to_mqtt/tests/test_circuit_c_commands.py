import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from circuit_c_commands import CircuitCommands


class Bus:
    def __init__(self):
        self.registers = {35:230,36:230,37:150,38:8,427:0,428:32}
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

    def send(self, retained=False, **changes):
        request = {"id":"a"*32,"regime":"day","before":230,"target":225,
                   "owner":None,"expires":self.now+80,**changes}
        self.bridge.enqueue(json.dumps(request).encode(),retained,self.now)
        return self.bridge.apply(self.bus,10,self.now)

    def test_reads_back_physical_command_and_refuses_duplicate(self):
        self.assertTrue(self.send(regime="night"))
        self.assertEqual(self.bridge.verify(self.bus.registers),{"night":"a"*32})
        self.assertFalse(self.send(regime="night"))
        self.assertEqual(self.bus.writes,[(36,225)])

    def test_compares_mode_pumps_baseline_and_owner(self):
        for register,value in ((38,4),(427,32),(428,0),(35,235)):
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
