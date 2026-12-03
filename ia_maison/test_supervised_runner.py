from datetime import datetime
import tempfile
from pathlib import Path
from types import MappingProxyType
import unittest

from supervised_runner import PilotRunner
from supervised_schedule import DAYS, read_schedule
from supervised_transport import DanfossModes, RoomSnapshot, WriteOutcome, ROOM

NOW=datetime.fromisoformat("2026-12-03T10:33:00+01:00").timestamp()
WEEK=MappingProxyType({day:("06:00-22:00",) for day in DAYS})

class Clock:
    def __init__(self):self.now=NOW
    def __call__(self):return self.now
    def sleep(self,s):self.now+=s

class Transport:
    def __init__(self,clock):
        self.clock=clock; self.target=21.5;self.temp=20.5;self.last=NOW-30;self.context="initial_context_identifier"
        self.stopped=True;self.writes=[];self.verify=True;self.manual=False
    def read_room(self,entity):
        return RoomSnapshot(entity,"auto","Normal",self.target,self.temp,self.clock(),self.last,self.clock(),self.context,WEEK,21.5,19.)
    def read_danfoss_modes(self):
        return DanfossModes("manual" if self.manual else "schedule","schedule","at_home",self.clock())
    def old_regulator_stopped(self): return self.stopped
    def set_temperature(self,entity,value,expected):
        self.writes.append(value);started=self.clock()
        self.target=value;self.clock.sleep(.5);self.last=self.clock();self.context="written_context_identifier_"+str(len(self.writes))
        return WriteOutcome("dispatch_accepted",started,self.context,expected)
    def verify_target(self,entity,value,previous,when,context=None):
        return WriteOutcome("ha_observed" if self.verify else "ha_observed_unattributed",when,self.context,self.read_room(entity))

class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.clock=Clock(); self.api=Transport(self.clock)
        self.path=Path(self.temp.name)/"pilot.json"
        self.runner=self.make()
    def make(self,enabled=True):
        return PilotRunner(self.path,"",enabled=enabled,transport=self.api,clock=self.clock,sleep=self.clock.sleep)

    def test_owner_request_then_readback_and_restore(self):
        self.assertEqual(self.runner.action("start")["status"],"held")
        self.assertEqual(self.runner.action("start",accept_manual_fallback=True)["status"],"active")
        self.assertEqual(self.runner.action("restore",session_id=self.runner.view()["session_id"])["status"],"restored")
        self.assertEqual(self.api.writes,[22.,21.5])
        self.assertEqual(self.runner.action("ack",session_id=self.runner.view()["session_id"])["status"],"verified_and_closed")

    def test_deadline_restores_when_context_unchanged(self):
        self.runner.action("start",accept_manual_fallback=True)
        self.clock.now=self.runner.journal.read().restore_due_s+.1
        self.runner.tick()
        self.assertEqual(self.api.writes,[22.,21.5])
        self.assertEqual(self.runner.view()["status"],"restored")

    def test_room_temperatures_now_at_comfort(self):
        self.runner.action("start",accept_manual_fallback=True)
        self.api.temp=21.5
        self.runner.tick()
        self.assertEqual(self.api.writes,[22.,21.5])

    def test_no_write_when_disabled_or_old_pilot_on(self):
        self.make(False).action("start",accept_manual_fallback=True)
        self.api.stopped=False
        self.assertEqual(self.runner.action("start",accept_manual_fallback=True)["status"],"held")
        self.assertEqual(self.api.writes,[])

    def test_manual_replacement_never_overwritten(self):
        self.runner.action("start",accept_manual_fallback=True)
        self.api.target=23;self.api.context="operator_changed_thermostat"
        self.runner.tick()
        self.assertEqual(self.api.writes,[22.])
        self.assertEqual(self.runner.view()["status"],"manual_attention")

    def test_restart_never_reissues(self):
        self.runner.action("start",accept_manual_fallback=True)
        resumed=self.make()
        self.assertEqual(resumed.view()["status"],"manual_attention")
        resumed.tick()
        self.assertEqual(self.api.writes,[22.])

    def test_unattributed_receipt_never_retried(self):
        self.api.verify=False
        self.assertEqual(self.runner.action("start",accept_manual_fallback=True)["status"],"manual_attention")
        self.runner.tick()
        self.assertEqual(self.api.writes,[22.])

    def _changed_context(self):
        self.assertEqual(self.runner.action("start",accept_manual_fallback=True)["status"],"active")
        self.clock.sleep(60);self.api.temp=20.6;self.api.last=self.clock();self.api.context="telemetry_context_unknown"
        self.runner.tick()
        self.assertEqual(self.api.writes,[22.])
        self.assertEqual(self.runner.view()["status"],"manual_attention")

    def test_telemetry_same_context_restores(self):
        self.runner.action("start",accept_manual_fallback=True)
        self.clock.now=self.runner.journal.read().restore_due_s+.1
        self.api.temp=20.6;self.api.last=self.clock()
        self.runner.tick()
        self.assertEqual(self.api.writes,[22.,21.5])
        self.assertEqual(self.runner.view()["status"],"restored")

    def test_changed_context_requires_explicit_operator_return(self):
        self._changed_context()
        self.assertTrue(self.runner.view()["can_confirm_restore"])
        self.assertEqual(self.runner.action("confirm_restore",session_id=self.runner.view()["session_id"])["status"],"held")
        self.assertEqual(self.runner.action("confirm_restore",accept_manual_fallback=True,session_id=self.runner.view()["session_id"])["status"],"restored")
        self.assertEqual(self.api.writes,[22.,21.5])

    def test_operator_restore_refuses_different_target(self):
        self._changed_context();self.api.target=23.
        self.assertEqual(self.runner.action("confirm_restore",accept_manual_fallback=True,session_id=self.runner.view()["session_id"])["status"],"held")
        self.assertEqual(self.api.writes,[22.])

    def test_operator_restore_refuses_after_deadline(self):
        self._changed_context();self.clock.now=self.runner.journal.read().deadline_s
        self.assertFalse(self.runner.view()["can_confirm_restore"])
        self.assertEqual(self.runner.action("confirm_restore",accept_manual_fallback=True,session_id=self.runner.view()["session_id"])["status"],"held")
        self.assertEqual(self.api.writes,[22.])

    def test_operator_restore_refuses_after_restart(self):
        self._changed_context();resumed=self.make()
        self.assertFalse(resumed.view()["can_confirm_restore"])
        self.assertEqual(resumed.action("confirm_restore",accept_manual_fallback=True,session_id=resumed.view()["session_id"])["status"],"held")
        self.assertEqual(self.api.writes,[22.])

    def test_operator_restore_refuses_if_c_restarted(self):
        self._changed_context();self.api.stopped=False
        self.assertEqual(self.runner.action("confirm_restore",accept_manual_fallback=True,session_id=self.runner.view()["session_id"])["status"],"held")
        self.assertEqual(self.api.writes,[22.])

    def test_operator_restore_no_retry_if_readback_unknown(self):
        self._changed_context();self.api.verify=False
        self.assertEqual(self.runner.action("confirm_restore",accept_manual_fallback=True,session_id=self.runner.view()["session_id"])["status"],"manual_attention")
        self.assertEqual(self.runner.action("confirm_restore",accept_manual_fallback=True,session_id=self.runner.view()["session_id"])["status"],"held")
        self.assertEqual(self.api.writes,[22.,21.5])

    def test_native_bound_comes_from_weekly_program_not_command(self):
        native=read_schedule(dict(WEEK),21.5,19,NOW)
        self.assertEqual(native[2],21.5)
        self.assertEqual(datetime.fromtimestamp(native[1],datetime.fromisoformat("2026-12-03T22:00:00+01:00").tzinfo).hour,22)
        self.assertIsNone(read_schedule(dict(WEEK),22,19,NOW))

    def test_old_tab_cannot_confirm_new_session(self):
        self._changed_context()
        first=self.runner.view()["session_id"]
        self.assertEqual(self.runner.action("confirm_restore",accept_manual_fallback=True,session_id=first)["status"],"restored")
        self.assertEqual(self.runner.action("ack",session_id=first)["status"],"verified_and_closed")
        self.api.writes.clear()
        self._changed_context()
        second=self.runner.view()["session_id"]
        self.assertNotEqual(first,second)
        before=self.runner.journal.read()
        self.assertEqual(self.runner.action("confirm_restore",accept_manual_fallback=True,session_id=first)["status"],"stale_session")
        self.assertEqual(self.runner.journal.read(),before)
        self.assertEqual(self.api.writes,[22.])
        self.assertEqual(self.runner.action("confirm_restore",accept_manual_fallback=True,session_id=second)["status"],"restored")
        self.assertEqual(self.api.writes,[22.,21.5])

    def test_stale_restore_and_ack_cannot_touch_current_session(self):
        self.runner.action("start",accept_manual_fallback=True)
        sid=self.runner.view()["session_id"]
        self.assertEqual(self.runner.action("restore",session_id="old")["status"],"stale_session")
        self.assertEqual(self.api.writes,[22.])
        self.assertEqual(self.runner.action("restore",session_id=sid)["status"],"restored")
        self.assertEqual(self.runner.action("ack",session_id="old")["status"],"stale_session")
        self.assertEqual(self.runner.view()["session_id"],sid)
        self.assertEqual(self.runner.action("ack",session_id=sid)["status"],"verified_and_closed")
        self.assertIsNone(self.runner.view()["session_id"])

    def test_missing_session_refused_before_any_write(self):
        self._changed_context()
        for action in ("restore","confirm_restore","ack"):
            self.assertEqual(self.runner.action(action,accept_manual_fallback=True)["status"],"stale_session")
        self.assertEqual(self.api.writes,[22.])
