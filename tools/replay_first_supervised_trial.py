"""Generate a synthetic, offline trace using the add-on, bridge and existing dashboard."""
import argparse
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"tests"), str(ROOT/"ia_maison")]
from test_circuit_supervised_restart import RestartRig, lab
import heating_dashboard_http
import heating_history
import heating_journal


def nominal():
    case = unittest.TestCase()
    try:
        rig = RestartRig(case)
        rig.run(150)
        case.assertEqual([v for _,_,v in rig.bus.writes],[225,230])
        case.assertEqual(len(rig.commands),2)
        case.assertEqual(rig.journal["supervised_circuit_trial"]["state"],"restored")
        first, second = rig.commands
        case.assertEqual(second[1]["owner"],first[1]["id"])
        return {"intent_at":first[0]-lab.T, "return_requested_at":second[0]-lab.T,
                "deadline_at":first[1]["return_by"]-lab.T, "commands":len(rig.commands),
                "bridge_write_times":[t-lab.T for t,_,_ in rig.bus.writes],
                "final_state":rig.journal["supervised_circuit_trial"]["state"]}
    finally:
        case.doCleanups()


def replay(destination):
    normal = nominal()
    case = unittest.TestCase()
    try:
        rig = RestartRig(case)
        started, cmd = rig.start_trial()
        deadline = cmd["return_by"]
        # IA and MQTT are down. Only the existing bridge and simulated bus run.
        rig.mqtt = False
        rig.poll_bridge(started+1)
        rig.poll_bridge(deadline-1)
        case.assertEqual([x[2] for x in rig.bus.writes], [225])
        rig.poll_bridge(deadline)
        rig.poll_bridge(deadline+1)
        owners, status = rig.worker.evidence(rig.bus.registers)
        receipt = status["trial_guard"]
        case.assertEqual((owners,receipt["id"],receipt["state"],receipt["source"]),
                         ({},cmd["id"],"restored","bridge_deadline"))
        rig.mqtt = True
        rig.jump_to(deadline+60)
        rig.run(rig.case.minute + 3, "disarmed")
        case.assertEqual(rig.journal["supervised_circuit_trial"]["state"], "restored")
        case.assertEqual(len(rig.commands),1)
        case.assertEqual([value for _,_,value in rig.bus.writes],[225,230])
        raw = heating_history.local_events(rig.case.root/"heating_journal_v3.sqlite3")
        # Route the same journal through the display's explicit replay mode.
        journal_path = rig.case.root/"offline_replay.json"
        raw["mode"] = "replay"
        journal_path.write_text(json.dumps(raw,ensure_ascii=False,allow_nan=False))
        with patch.object(heating_dashboard_http,"REPLAY_FILE",journal_path):
            status_code, html, _ = heating_dashboard_http.get_journal("/chauffage?mode=replay",rig.case.root,rig.case.now)
            case.assertEqual(status_code,200)
            case.assertIn("REJEU",html.decode("utf-8"))
            status_code, body, _ = heating_dashboard_http.get_journal("/api/v3/heating-journal?mode=replay",
                                                                     rig.case.root,rig.case.now)
            snapshot=json.loads(body)
            case.assertEqual((status_code,snapshot["supervised_trial"]["state"]),(200,"restored"))
        timeline = []
        last = None
        for entry in raw["events"]:
            trial = entry.get("supervised_trial") or {}
            key = (trial.get("enabled_mode"),trial.get("state"),trial.get("guard_state"))
            if key != last:
                timeline.append({"second_since_boot":int(heating_journal.timestamp(entry["at"])-lab.T),
                                 "mode":key[0],"controller":key[1],"bridge":key[2]})
            last=key
        report = {"scenario":"synthetic", "normal":normal, "clock_unit":"seconds_since_boot",
                  "first_operator_selection":"armed", "mqtt_commands":len(rig.commands),
                  "initial_intent_at":started-lab.T, "deadline_at":deadline-lab.T,
                  "register_writes":[{"at":t-lab.T, "register":r,"value_c":v/10} for t,r,v in rig.bus.writes],
                  "bridge_confirmation_source":receipt["source"],"final_state":snapshot["supervised_trial"]["state"],
                  "controller_observations":timeline}
        destination.mkdir(exist_ok=True,parents=True)
        (destination/"Essai_unique_rejeu.html").write_bytes(html)
        (destination/"Chronologie_essai_unique.json").write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n")
        return report
    finally:
        case.doCleanups()


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination",type=Path)
    print(json.dumps(replay(parser.parse_args().destination),indent=2,ensure_ascii=False))
