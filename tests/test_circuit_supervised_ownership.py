"""Cross-add-on ownership at observable native interventions and during concurrent STOPs."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from test_circuit_supervised_restart import RestartRig, Response, bridge, lab


class OwnershipTests(unittest.TestCase):
    def setUp(self):
        self.rig = RestartRig(self)
        self.local_stops = []
        self.before_stop_delivery = None
        self.publish_temperature = self.rig.case.publish
        self.rig.case.publish = self.deliver

    def status(self):
        rig = self.rig
        return rig.worker.evidence(rig.bus.registers)[1]

    def values_written(self):
        return [value for _, _, value in self.rig.bus.writes]

    def operator_command(self, operation, when):
        rig = self.rig
        payload = {"operation":operation, "id":("b" if operation=="stop" else "c")*32,
                   "gate":rig.worker.gate, "expires":when+90}
        if operation=="rearm":
            payload["before"] = rig.bus.registers[35]
        rig.worker.enqueue(json.dumps(payload).encode(), False, when)
        return payload

    def run_with_stop_option(self, until, before_delivery=None):
        rig = self.rig
        write_text = Path.write_text

        def options(path, data, *args, **kwargs):
            if path == rig.case.root/"options.json":
                data = json.dumps({**json.loads(data), "circuit_c_stop":True})
            return write_text(path, data, *args, **kwargs)

        with patch.object(Path, "write_text", options), patch.object(self, "before_stop_delivery", before_delivery):
            rig.run(until, "armed")

    def deliver(self, request, timeout):
        rig = self.rig
        payload = json.loads(json.loads(request.data)["payload"])
        if payload.get("operation") not in ("stop", "trial_stop"):
            return self.publish_temperature(request, timeout)
        self.local_stops.append(payload)
        self.assertEqual(rig.journal["circuit_request"]["id"], payload["id"])
        if self.before_stop_delivery is not None:
            self.before_stop_delivery(payload)
        rig.worker.enqueue(json.dumps(payload).encode(), False, rig.case.now)
        return Response(request.full_url, {})

    def assert_cancelled_after_bridge_rearm(self):
        rig = self.rig
        self.assertEqual(self.status()["state"], "stopped")
        # Explicitly rearm the bridge hardware. A still-armed add-on option
        # cannot spend again an authorization that a previous STOP cancelled.
        self.operator_command("rearm", rig.case.now)
        rig.poll_bridge(rig.case.now)
        self.assertEqual(self.status()["state"], "ready")
        rig.run(rig.case.minute+68, "armed")
        self.assertEqual(rig.journal["supervised_circuit_trial"]["state"], "cancelled")
        self.assertEqual(self.values_written(), [])
        self.assertEqual(rig.commands, [])

    def test_local_stop_before_planning_cancels_across_restart_and_rearm(self):
        rig = self.rig
        rig.run(1)
        self.assertEqual(rig.journal["supervised_circuit_trial"]["state"], "armed")
        self.run_with_stop_option(4)
        # This coordinator owns neither a sent trial nor a lease. Its local STOP
        # just cancels permission, leaving other clients on the same bridge alone.
        self.assertEqual(self.local_stops, [])
        self.assertEqual(self.status()["state"], "ready")
        self.assertEqual(rig.journal["supervised_circuit_trial"]["state"], "cancelled")
        self.operator_command("stop", rig.case.now)
        rig.poll_bridge(rig.case.now)
        self.assert_cancelled_after_bridge_rearm()

    def test_observed_external_stop_before_planning_cancels_across_restart_and_rearm(self):
        rig = self.rig
        rig.run(1)
        self.operator_command("stop", rig.case.now)
        rig.poll_bridge(rig.case.now)
        rig.run(4)
        self.assert_cancelled_after_bridge_rearm()

    def test_stop_fences_outward_mqtt_message_already_sent_but_not_yet_delivered(self):
        rig = self.rig
        rig.mqtt = False
        rig.run(51)
        self.assertEqual(len(rig.offline_messages), 1)
        sent, outward = rig.commands[0]
        self.assertEqual(self.values_written(), [])
        self.run_with_stop_option(52)
        self.assertEqual(len(self.local_stops), 1)
        stop = self.local_stops[0]
        self.assertEqual((stop["operation"],stop.get("trial_id"),stop.get("trial_gate"),stop.get("return_by")),
                         ("trial_stop",outward["id"],outward["gate"],outward["return_by"]))
        self.assertEqual(self.status()["state"], "stopped")
        self.assertNotEqual(self.status()["gate"], outward["gate"])
        # Delivery is still within the original MQTT operation's lifetime.
        late = sent + 62
        self.assertLess(late, outward["expires"])
        rig.mqtt = True
        rig.worker.enqueue(rig.offline_messages[0], False, late)
        rig.poll_bridge(late)
        self.assertEqual(self.values_written(), [])
        self.operator_command("rearm", rig.case.now)
        rig.poll_bridge(rig.case.now)
        rig.run(125, "armed")
        self.assertEqual((rig.bus.registers[35], len(rig.commands)), (230, 1))
        self.assertEqual(self.values_written(), [])

    def test_local_stop_after_last_read_cannot_displace_a_different_trial(self):
        rig = self.rig
        # A has durably reserved and sent its own trial, but the broker has not
        # delivered it; the actual bridge has no lease during the preceding read.
        rig.mqtt = False
        rig.run(51)
        _, a = rig.commands[0]
        b = {**a, "id":"d"*32, "return_by":a["return_by"]-60}

        def authorize_b_before_delivery(stop):
            self.assertEqual(self.status()["trial_guard"]["state"], "idle")
            at = rig.case.now
            b["expires"] = at+60
            with patch.object(bridge.time, "monotonic", return_value=at-lab.T):
                rig.worker.enqueue(json.dumps(b).encode(), False, at)
            rig.poll_bridge(at)
            self.assertEqual(self.status()["trial_guard"]["id"], b["id"])

        self.run_with_stop_option(52, authorize_b_before_delivery)
        self.assertEqual(len(self.local_stops), 1)
        self.assertEqual(self.local_stops[0].get("trial_id"), a["id"])
        owners, status = rig.worker.evidence(rig.bus.registers)
        self.assertEqual((owners.get("day"),status["gate"],status["state"]), (b["id"],b["gate"],"ready"))
        self.assertEqual(status["trial_guard"]["state"], "active")
        self.assertEqual(self.values_written(),[225])
        self.assertNotIn(rig.journal["supervised_circuit_trial"]["state"],("active","restored"))
        # B retains its own return schedule; its distinct receipt cannot close A.
        rig.poll_bridge(b["return_by"])
        rig.jump_to(b["return_by"]+60)
        rig.run(rig.case.minute+3,"disarmed")
        self.assertNotEqual(rig.journal["supervised_circuit_trial"]["state"],"restored")
        self.assertEqual((self.status()["trial_guard"]["id"],self.values_written()),(b["id"],[225,230]))
        self.assertTrue(all((p["operation"],p.get("trial_id"),p.get("trial_gate"),p.get("return_by")) ==
                            ("trial_stop",a["id"],a["gate"],a["return_by"]) for p in self.local_stops))

    def assert_restoration_after_overlapping_stop(self, first, when, source):
        rig = self.rig
        stopped = self.operator_command("stop", when)
        self.assertNotEqual(rig.worker.gate, first["gate"])
        rig.bus.registers[427] = 0
        rig.bus.readback_available = True
        rig.poll_bridge(when+1)
        status = self.status()
        self.assertEqual((status["state"], status["restoration"], status["id"]),
                         ("stopped","confirmed",stopped["id"]))
        self.assertEqual((status["trial_guard"]["id"],status["trial_guard"]["source"]),
                         (first["id"],source))
        rig.jump_to(when+62)
        rig.run(rig.case.minute+2, "disarmed")
        permit = rig.journal["supervised_circuit_trial"]
        self.assertEqual(permit["state"], "restored")
        self.assertEqual((status["trial_guard"].get("stop_id"), permit.get("stop_id")),
                         (stopped["id"], stopped["id"]))
        self.assertEqual((permit.get("operator_stop"), permit.get("return_source")), ("confirmed", source))
        self.assertEqual(self.values_written(), [225,230])
        self.assertNotIn("day", rig.worker.evidence(rig.bus.registers)[0])

    def test_stop_during_deferred_deadline_preserves_original_return_source(self):
        rig = self.rig
        _, first = rig.start_trial()
        due = first["return_by"]
        rig.bus.registers[427] = 32
        rig.poll_bridge(due)
        self.assertEqual(self.status()["trial_guard"]["state"], "return_pending")
        self.assert_restoration_after_overlapping_stop(first, due+1, "bridge_deadline")
        self.assertEqual(len(rig.commands), 1)

    def test_stop_during_controller_return_readback_preserves_original_source(self):
        rig = self.rig
        _, first = rig.start_trial()
        rig.bus.readback_available = False
        while len(rig.commands)<2 and rig.case.minute<58:
            rig.run(rig.case.minute,"disarmed")
        self.assertEqual(len(rig.commands), 2)
        sent, returning = rig.commands[-1]
        guard = self.status()["trial_guard"]
        self.assertEqual((guard["state"],guard["return_id"]), ("awaiting_return",returning["id"]))
        self.assert_restoration_after_overlapping_stop(first,sent+5,"controller_return")
        self.assertEqual(len(rig.commands), 2)

    def assert_contradiction_during_readback(self, returning):
        rig = self.rig
        rig.bus.readback_available = returning
        started, first = rig.start_trial()
        when = first["return_by"] if returning else started
        rig.bus.readback_available = False
        if returning:
            rig.poll_bridge(when)
        self.assertEqual(self.status()["trial_guard"]["state"], "awaiting_return" if returning else "awaiting_start")
        rig.bus.registers[35] = 215
        rig.worker.observe_complete_scan(rig.bus.registers, when+1)
        rig.bus.registers[35] = 230 if returning else 225
        rig.bus.readback_available = True
        rig.poll_bridge(when+4)
        self.assertEqual(self.status()["trial_guard"]["state"], "unverified")
        self.assertFalse(rig.worker.evidence(rig.bus.registers)[0])
        rig.jump_to(when+60)
        rig.run(rig.case.minute+2,"disarmed")
        self.assertNotIn(rig.journal["supervised_circuit_trial"]["state"], ("active","restored","restored_history"))
        self.assertEqual(self.values_written(), [225,230] if returning else [225])

    def test_new_scan_contradicts_start_before_direct_readback(self):
        self.assert_contradiction_during_readback(False)

    def test_new_scan_contradicts_return_before_direct_readback(self):
        self.assert_contradiction_during_readback(True)

    def assert_partial_guard_preserves_contradiction(self, register, manual_value, raises):
        rig = self.rig
        _, first = rig.start_trial()
        due = first["return_by"]
        rig.bus.registers[register] = manual_value
        read = rig.bus.masterReadAnalog
        def missing_pump(panel, address, count, timeout):
            if address == 427:
                if raises:
                    raise OSError("synthetic pump read timeout")
                return None
            return read(panel,address,count,timeout)
        with patch.object(rig.bus, "masterReadAnalog", missing_pump):
            rig.poll_bridge(due)
        rig.bus.registers[register] = 225 if register==35 else 4
        rig.poll_bridge(due+1)
        self.assertEqual(self.values_written(), [225])
        self.assertEqual(self.status()["trial_guard"]["state"], "unverified")

    def test_observed_native_setting_survives_missing_pump_frame(self):
        self.assert_partial_guard_preserves_contradiction(35,215,False)

    def test_observed_native_regime_survives_pump_timeout(self):
        self.assert_partial_guard_preserves_contradiction(38,8,True)

    def test_native_change_during_final_pump_read_at_start_is_preserved(self):
        rig = self.rig
        read = rig.bus.masterReadAnalog
        pump_reads = []
        def native_change_after_reservation(panel, address, count, timeout):
            values = read(panel,address,count,timeout)
            if address == 427:
                pump_reads.append(address)
                if len(pump_reads) == 2:
                    # First guard accepted, durable marker now reserved.
                    rig.bus.registers[35] = 215
            return values
        with patch.object(rig.bus, "masterReadAnalog", native_change_after_reservation):
            rig.run(51)
        self.assertEqual(len(rig.commands),1)
        self.assertEqual(pump_reads,[427,427])
        self.assertEqual((rig.bus.registers[35],self.values_written()),(215,[]))
        self.assertEqual(self.status()["trial_guard"]["state"],"unverified")

    def test_native_change_during_pump_read_is_seen_before_return_write(self):
        rig = self.rig
        _, first = rig.start_trial()
        read = rig.bus.masterReadAnalog
        def intervening_native_change(panel, address, count, timeout):
            values = read(panel,address,count,timeout)
            if address == 427:
                rig.bus.registers[35] = 215
            return values
        with patch.object(rig.bus,"masterReadAnalog",intervening_native_change):
            rig.poll_bridge(first["return_by"])
        self.assertEqual(rig.bus.registers[35], 215)
        self.assertEqual(self.values_written(), [225])
        self.assertEqual(self.status()["trial_guard"]["state"], "unverified")

    def test_unobservable_native_write_after_all_reads_can_still_be_overwritten(self):
        rig = self.rig
        _, first = rig.start_trial()
        write = rig.bus.masterWriteAnalog
        seen_before_write = []
        def at_native_write(panel, address, data):
            # No further read separates these operations on this Modbus panel.
            rig.bus.registers[address] = 215
            seen_before_write.append(rig.bus.registers[address])
            return write(panel,address,data)
        with patch.object(rig.bus, "masterWriteAnalog", at_native_write):
            rig.poll_bridge(first["return_by"])
        self.assertEqual(seen_before_write,[215])
        self.assertEqual(rig.bus.registers[35],230)
        self.assertEqual(self.values_written(),[225,230])

    def test_later_native_value_is_preserved_after_confirmed_return(self):
        rig = self.rig
        _, first = rig.start_trial()
        due = first["return_by"]
        rig.poll_bridge(due)
        rig.bus.registers[35] = 215
        rig.worker.observe_complete_scan(rig.bus.registers,due+2)
        self.assertEqual(self.status()["trial_guard"]["state"],"restored_history")
        rig.jump_to(due+60)
        rig.run(rig.case.minute+3,"disarmed")
        self.assertEqual(rig.journal["supervised_circuit_trial"]["state"],"restored_history")
        self.assertEqual((rig.bus.registers[35],self.values_written()),(215,[225,230]))
