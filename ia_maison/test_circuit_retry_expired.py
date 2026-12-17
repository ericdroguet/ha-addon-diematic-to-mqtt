"""A never-started permit may be replaced at most once, without any command."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

import house_control as h

NOW = 100000.
EXPIRED = {"state":"expired","armed_at":NOW-86401,"arm_expires_at":NOW-1}


class RetryExpiredPermitTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "house_control.json"
        self.backend = Mock()

    def init(self, *, enabled=True, stop=False, mode="armed", opt=str(EXPIRED["armed_at"]), icon=True):
        co = h.Coordinator(self.path, self.backend, enabled=enabled, adaptive_c=True,
                           stop_c=stop, retry_expired_unstarted=opt,
                           circuit_c_supervised_trial=mode)
        co.circuit_c_ambient_sources = {h.SALON:h.SALON if icon else h.SALON_PROBE}
        return co

    def seed(self, permit=None, **context):
        self.path.write_text(json.dumps({"schema":1,"phase":"idle","events":[],
            "supervised_circuit_trial": EXPIRED if permit is None else permit, **context}))

    def test_expired_without_dispatch_retried_once_and_persisted(self):
        self.seed()
        co = self.init()
        co.observe_trial_permit(NOW)
        self.assertTrue(co.fresh_trial_permit(NOW))
        self.assertEqual(co.data["retired_unstarted_circuit_trial"], EXPIRED)
        co = self.init()
        co.observe_trial_permit(NOW+1)
        self.assertEqual(co.data["supervised_circuit_trial"]["armed_at"], NOW)
        co.observe_trial_permit(NOW+86400)
        co = self.init()
        co.observe_trial_permit(NOW+86401)
        self.assertEqual(co.data["supervised_circuit_trial"]["state"], "expired")
        self.assertFalse(co.fresh_trial_permit(NOW+86401))
        self.backend.assert_not_called()
        self.assertEqual(self.backend.mock_calls, [])

    def test_no_retry_if_not_explicit_or_icon_not_selected(self):
        for args in ({"opt":""},{"opt":"1"},{"mode":"disarmed"},{"enabled":False},{"stop":True},{"icon":False}):
            with self.subTest(args=args):
                self.seed()
                c = self.init(**args)
                c.observe_trial_permit(NOW)
                self.assertEqual(c.data["supervised_circuit_trial"], EXPIRED)
                self.assertNotIn("retired_unstarted_circuit_trial", c.data)

    def test_never_retry_uncertain_started_or_active_context(self):
        for args in (
            {"permit": {**EXPIRED,"started_at":NOW-86100}},
            {"permit": {**EXPIRED,"state":"uncertain"}},
            {"permit": {**EXPIRED,"arm_expires_at":NOW+1}},
            {"phase":"attention"},
            {"circuit_request":{"id":"pending"}},
            {"circuit_operator":{"state":"stopped"}},
        ):
            with self.subTest(args=args):
                self.seed(**args)
                c = self.init()
                c.observe_trial_permit(NOW)
                self.assertNotIn("retired_unstarted_circuit_trial", c.data)
                self.assertFalse(c.fresh_trial_permit(NOW))
