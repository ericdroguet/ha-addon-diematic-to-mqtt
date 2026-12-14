"""No-network rehearsal of rollback with two pre-campaign volume snapshots."""
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
RELEASE = "db4d313ec3623300e3169b38a30c860a0a50f7fd"
OFF = {
    "house_control_enabled": False,
    "circuit_c_adaptive_enabled": False,
    "active_circuit_c_enabled": False,
    "supervised_pilot_enabled": False,
    "circuit_c_stop": False,
    "circuit_c_rearm": "",
}


def verified_options(case, selected):
    path = case.root / "options.json"
    write = Path.write_text

    def install(target, data, *args, **kwargs):
        if target == path:
            data = json.dumps({**json.loads(data), **selected})
        return write(target, data, *args, **kwargs)

    return patch.object(Path, "write_text", install)


class RollbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def completed_campaign(self):
        from test_circuit_supervised_restart import RestartRig, bridge

        rig = RestartRig(self)
        # Model independently restored add-on volumes and an independent operator record.
        bridge_volume = self.tmp / "bridge"
        bridge_volume.mkdir()
        rig.trial_path = bridge_volume / "trial.json"
        rig.worker = bridge.CircuitCommands(trial_path=rig.trial_path)
        external = self.tmp / "operator.json"
        external.write_text(json.dumps({"state": "authorized", "at": rig.case.now}))
        with verified_options(rig.case, {**OFF, "circuit_c_supervised_trial": "disarmed"}):
            rig.run(0, "disarmed")
        self.assertEqual(rig.journal["phase"], "idle")
        self.assertFalse(rig.trial_path.exists())
        # Backup taken after selecting armed but before that startup/first intention.
        opts_path = rig.case.root / "options.json"
        opts = json.loads(opts_path.read_text())
        opts.update(circuit_c_supervised_trial="armed",
                    house_control_enabled=True, circuit_c_adaptive_enabled=True)
        opts_path.write_text(json.dumps(opts))
        shutil.copytree(rig.case.root, self.tmp / "snapshot_ia")
        shutil.copytree(bridge_volume, self.tmp / "snapshot_bridge")

        _, command = rig.start_trial(until=55)
        external.write_text(json.dumps({"state": "consumed", "id": command["id"]}))
        deadline = command["return_by"]
        rig.poll_bridge(deadline)
        receipt = rig.worker.evidence(rig.bus.registers)[1]["trial_guard"]
        self.assertEqual((receipt["id"], receipt["state"], receipt["value"]),
                         (command["id"], "restored", 230))
        rig.jump_to(deadline + 60)
        rig.run(rig.case.minute + 1, "disarmed")
        self.assertEqual(rig.journal["supervised_circuit_trial"]["state"], "restored")
        external.write_text(json.dumps({"campaign": "consumed", "receipt": receipt}))
        self.assertEqual([write[2] for write in rig.bus.writes], [225, 230])

        # Fresh volumes and worker; physical register and external receipt are not rewound.
        rig.case.root = self.tmp / "restored_ia"
        restored_bridge = self.tmp / "restored_bridge"
        shutil.copytree(self.tmp / "snapshot_ia", rig.case.root)
        shutil.copytree(self.tmp / "snapshot_bridge", restored_bridge)
        rig.trial_path = restored_bridge / "trial.json"
        rig.worker = bridge.CircuitCommands(trial_path=rig.trial_path)
        self.assertEqual(json.loads((rig.case.root / "options.json").read_text())["circuit_c_supervised_trial"],
                         "armed")
        self.assertNotIn("id", rig.journal.get("supervised_circuit_trial", {}))
        self.assertEqual(rig.worker.trial.state, "idle")
        self.assertEqual(rig.bus.registers[35], 230)
        self.assertEqual(json.loads(external.read_text())["receipt"]["id"], command["id"])
        return rig

    def test_double_restore_explicit_disarm_after_attributed_return(self):
        from test_circuit_supervised_restart import ambient

        rig = self.completed_campaign()
        until = rig.case.minute + 185
        sends, writes = list(rig.commands), list(rig.bus.writes)
        poll = rig.original_wait
        observed = []

        def inspect(event, delay):
            status = ambient.app.STATUS
            observed.append(status["house_control"]["enabled"])
            self.assertFalse(status["active_circuit_c"]["enabled"])
            self.assertIsNone(ambient.app.SUPERVISED_WEB.runner)
            self.assertFalse(status["control"])
            poll(event, delay)

        rig.original_wait = inspect
        with verified_options(rig.case, {**OFF, "circuit_c_supervised_trial": "disarmed"}):
            rig.run(until, "disarmed")
        self.assertEqual(observed, [False] * 186)
        self.assertEqual((rig.commands, rig.bus.writes), (sends, writes))
        self.assertFalse(rig.trial_path.exists())

    def test_actual_02411_ordinary_step_control_and_locked_rollback(self):
        # No download. A shallow CI checkout may need a second pinned source checkout.
        supplied = os.environ.get("IA_MAISON_ROLLBACK_02411")
        if supplied:
            source = Path(supplied).resolve()
        else:
            if not shutil.which("git") or subprocess.run(
                    ["git", "-C", str(ROOT), "cat-file", "-e", RELEASE + "^{commit}"],
                    capture_output=True).returncode:
                self.skipTest("Provide the local 0.2.4.11 ia_maison directory via IA_MAISON_ROLLBACK_02411")
            archive = subprocess.check_output(["git", "-C", str(ROOT), "archive", RELEASE, "ia_maison"])
            with tarfile.open(fileobj=io.BytesIO(archive)) as files:
                files.extractall(self.tmp / "baseline", filter="data")
            source = self.tmp / "baseline" / "ia_maison"

        rig = self.completed_campaign()
        # Real historical app in a fresh interpreter with the restored IA volume and
        # the same physical day setting. Only synthetic telemetry and transport enter it.
        result = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), "--legacy",
                                 str(source), str(rig.case.root), str(rig.case.minute)],
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


def legacy_replay(source, snapshot, start_minute):
    import hashlib

    pins = {
        "app.py": "3f7cf91e05c7ac39d30ddbac910f2b561a083050e58f4554326643ed7fb00846",
        "house_control.py": "5d69df0c9f7f613fa422e925264076bd58bfebe9344c803d73b6f771d81a01f3",
    }
    for name, wanted in pins.items():
        if hashlib.sha256((source / name).read_bytes()).hexdigest() != wanted:
            raise ValueError(f"Historical source mismatch for {name}")
    sys.path[:0] = [str(source), str(ROOT / "ia_maison")]
    from test_circuit_ambient_main import CircuitAmbientMainTest, app, lab

    if Path(app.__file__).resolve() != source / "app.py":
        raise AssertionError("The historical entry point was not loaded")
    for enabled in (True, False):
        case = CircuitAmbientMainTest()
        case.setUp()
        try:
            shutil.copytree(snapshot, case.root, dirs_exist_ok=True)
            # On .11 the radiator and independent probe must agree. Same data in both runs.
            case.rows[lab.ROOM_D]["attributes"]["current_temperature"] = 21.5
            case.minute = start_minute
            case.now = lab.T + start_minute * 60
            opts = {**OFF, "house_control_enabled": enabled, "circuit_c_adaptive_enabled": enabled}
            with verified_options(case, opts):
                view = case.replay("warm", configured=False, minutes=start_minute + 185)
            configured = json.loads((case.root / "options.json").read_text())
            for key, expected in opts.items():
                case.assertEqual(configured[key], expected, key)
            case.assertNotIn("circuit_c_supervised_trial", configured)
            case.assertEqual(view["enabled"], enabled)
            if enabled:
                case.assertTrue(case.actions, view["decision"].get("adaptive_circuit"))
                first = case.actions[0]
                case.assertEqual((first.get("operation", "step"), first["before"], first["target"]),
                                 ("step", 230, 225))
                case.assertEqual(case.applied[0], first)
            else:
                case.assertEqual(view["session"]["phase"], "idle")
                case.assertEqual(case.actions, [])
                case.assertEqual(case.applied, [])
        finally:
            case.doCleanups()


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--legacy":
        legacy_replay(Path(sys.argv[2]), Path(sys.argv[3]), int(sys.argv[4]))
    else:
        unittest.main()
