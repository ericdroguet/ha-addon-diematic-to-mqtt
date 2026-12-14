"""The public MQTT handler and Diematic read-confirmation publisher with a simulated bus."""
import json
import logging
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"src"))
import Diematic32MQTT as mqtt_app
from circuit_c_commands import CircuitCommands, TOPIC_SUFFIX


class Bus:
    def __init__(self):
        self.values = {35:230, 36:230, 37:150, 38:4, 427:0, 428:32}
        self.writes = []

    def masterReadAnalog(self, panel, address, count, timeout):
        return {i:self.values[i] for i in range(address,address+count)}

    def masterWriteAnalog(self, panel, address, values):
        self.writes.append((address, *values))
        self.values[address] = values[0]
        return True


class SupervisedTransportTest(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.now = 1_800_000_000.
        self.enterContext(patch.object(mqtt_app.time, "time", side_effect=lambda:self.now))
        self.enterContext(patch.object(mqtt_app.time, "monotonic", side_effect=lambda:self.now - 1_800_000_000.))
        self.bridge = CircuitCommands(trial_path=Path(tmp)/"one_trial.json")
        self.bus = Bus()
        self.panel = SimpleNamespace(circuit_commands=self.bridge, verified_circuit_c=True, availability=True,
            registers=self.bus.values.copy(), last_complete_read_at=self.now-2,
            advanced_probe=SimpleNamespace(values={}), zoneCPump=True)
        self.topic = "lab/boiler" + TOPIC_SUFFIX
        self.enterContext(patch.multiple(mqtt_app, create=True, panel=self.panel, mqttTopicPrefix="lab/boiler",
            regulatorType="Diematic3", logger=logging.getLogger("trial-test")))

    def proof(self, refresh=False):
        if refresh:
            self.panel.registers = self.bus.values.copy()
            self.panel.last_complete_read_at = self.now
        return json.loads(mqtt_app.read_confirmation(self.panel, self.now, self.topic))

    def deliver(self, request, retain=False):
        mqtt_app.paramSet(None, None, SimpleNamespace(topic=self.topic, retain=retain,
                                                      payload=json.dumps(request).encode()))

    def tick(self, seconds):
        self.now += seconds
        self.bridge.apply(self.bus, 10, self.now)

    def test_real_mqtt_route_rejects_retained_and_cached_read_cannot_cancel_owned_restitution(self):
        initial = self.proof()
        command = {"id":"a"*32, "gate":initial["zone_c_bridge"]["gate"], "regime":"day", "expires":self.now+45,
                   "operation":"trial", "return_by":self.now+90*60, "before":230, "target":225, "owner":None}
        self.assertEqual(initial["zone_c_bridge"]["trial_guard_version"], 2)
        self.deliver(command, retain=True)
        self.tick(1)
        self.assertEqual(self.bus.writes, [])
        self.deliver(command)
        self.tick(1)
        self.tick(1)
        self.assertEqual(self.bus.writes, [(35,225)])
        # On reconnect the publisher can be asked to replay its still-fresh
        # preceding scan. Its 230 value predates the write and its direct readback.
        stale = self.proof()
        self.assertNotIn("zone_c_day", stale)
        self.assertNotIn("zone_c_bridge", stale)
        self.assertEqual(stale["hot_water_pump"], "off")
        self.now += 1
        current = self.proof(refresh=True)
        self.assertEqual(current["zone_c_bridge"]["trial_guard"]["state"], "active")
        self.assertEqual(current["zone_c_owners"], {"day":command["id"]})
        self.now = command["return_by"]
        self.tick(0)
        # At this instant the cached complete scan is too old to publish.
        self.assertEqual(mqtt_app.read_confirmation(self.panel,self.now,self.topic), "")
        self.tick(1)
        self.now += 1
        final = self.proof(refresh=True)
        self.assertEqual(self.bus.writes, [(35,225),(35,230)])
        self.assertEqual(final["zone_c_day"], 23)
        self.assertEqual(final["zone_c_bridge"]["trial_guard"]["state"], "restored")
        self.assertEqual(final["zone_c_bridge"]["trial_guard"]["id"], command["id"])
