"""Run the real add-on with the supervised laboratory transport and the V2 observer."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import UUID

import app
import house_control as h
import shadow_observation as shadow
import test_boost_fixtures as lab
import test_circuit_supervised_main as supervised


class InlineObserver(shadow.Observer):
    """The app fixture disables thread starts. Drain each real submission immediately."""

    def __init__(self, *args):
        super().__init__(*args)
        self.comparison = shadow.Comparison(*self.args)

    def submit(self, *args):
        super().submit(*args)
        if self.pending.empty():
            self.comparison.interrupt()
            return
        _, item = self.pending.get_nowait()
        now, raw, clean, cycles, live = item
        # The lab binds published hardware IDs to synthetic keys in both caches.
        clean = {lab._READ_BINDINGS.get(k, k):v for k,v in clean.items()}
        view = self.comparison.observe(now, lab.LabStates(raw), lab.LabStates(clean), cycles, live)
        self.publish(v2_observation=view)

    def close(self):
        self.comparison.close()


class ObservationMainTest(unittest.TestCase):
    def replay(self, enabled, *, mode="armed", minutes=53, fail_at=None, missing_at=None):
        bridge = supervised.SupervisedCircuitMainTest()
        self.addCleanup(bridge.doCleanups)
        bridge.setUp()
        bridge.use_icon()
        sim = bridge.sim
        acquire, wait = bridge.acquisition, bridge.next_poll
        read, capture = Path.read_text, shadow.capture
        calls, views = [], []
        options_path = sim.root / "options.json"
        injected = False

        def read_options(path, *args, **kwargs):
            nonlocal injected
            raw = read(path, *args, **kwargs)
            if path == options_path and not injected:
                injected = True
                return json.dumps(dict(json.loads(raw), chambre_valeric_danfoss=True,
                                       v2_observation_enabled=enabled))
            return raw

        def snapshot():
            calls.append(sim.now)
            raw = acquire()
            if sim.minute == missing_at:
                sim.rows[lab.ROOM_A].pop("last_reported", None)
            return raw

        def trace(event, delay):
            views.append(app.STATUS["v2_observation"])
            wait(event, delay)

        def sample(*args):
            if sim.minute == fail_at:
                raise OSError("collector unavailable")
            return capture(*args)

        bridge.acquisition, bridge.next_poll = snapshot, trace
        with (patch.object(Path, "read_text", read_options),
              patch.object(h, "uuid4", side_effect=(UUID(int=i) for i in range(1, 10))),
              patch.object(shadow, "capture", sample),
              patch.object(shadow, "Observer", InlineObserver)):
            bridge.run_addon(mode=mode, minutes=minutes, use_probe="salon_tv_icon")
        self.assertTrue(injected)
        self.assertTrue(all(v["control"] is False for v in views))
        self.assertEqual(sim.actions, sim.applied)
        self.assertEqual((sim.root / "v2_observation" / "comparison.sqlite3").exists(), enabled)
        live = dict(commands=sim.actions, sent_at=bridge.command_times, reads=calls,
                    templates=sim.template_reads, permits=bridge.statuses)
        bridge.doCleanups()
        return live, views

    def test_comparison_preserves_supervised_traffic_and_permission(self):
        reference, off = self.replay(False)
        live, views = self.replay(True)
        self.assertEqual(live, reference)
        self.assertEqual([cmd["target"] for cmd in live["commands"]], [225])
        self.assertTrue(all(not v["enabled"] for v in off))
        self.assertEqual(views[0]["state"], "waiting")
        self.assertEqual(views[-1]["state"], "blocked")

    def test_unarmed_proposal_cannot_issue_a_command(self):
        live, views = self.replay(True, mode="disarmed")
        self.assertFalse(live["commands"])
        self.assertEqual({p["state"] for _,p in live["permits"]}, {"disarmed"})
        self.assertEqual(views[0]["state"], "waiting")
        self.assertTrue(all(v["proposal"]["target"] is None for v in views[:51]))
        self.assertEqual(views[51]["proposal"]["target"], 22.5)
        self.assertEqual(views[51]["observed_c"], 23.)
        self.assertEqual(views[51]["evidence"]["observed_s"], 45*60)

    def test_one_missing_report_preserves_evidence_but_requires_fresh_readings(self):
        live, views = self.replay(True, mode="disarmed", missing_at=50, minutes=66)
        self.assertFalse(live["commands"])
        self.assertIn(lab.ROOM_A, views[50]["missing"])
        before, resumed = views[49]["evidence"], views[51]["evidence"]
        self.assertEqual(before["observed_s"], 43*60)
        self.assertEqual(resumed["observed_s"], before["observed_s"])
        self.assertEqual((resumed["unknown_s"], resumed["fresh_remaining_s"]), (120, 900))
        self.assertTrue(all(v["proposal"]["target"] is None for v in views[:66]))
        self.assertEqual(views[66]["evidence"]["fresh_remaining_s"], 0)
        self.assertEqual(views[66]["proposal"]["target"], 22.5)

    def test_capture_error_is_local_and_next_poll_recovers(self):
        live, views = self.replay(True, minutes=2, fail_at=1)
        self.assertEqual([v["state"] for v in views], ["waiting", "unavailable", "waiting"])
        self.assertEqual({p["state"] for _,p in live["permits"]}, {"armed"})
        self.assertFalse(live["commands"])
