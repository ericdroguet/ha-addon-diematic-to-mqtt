"""Chronological replay through Coordinator.step with an attributed, simulated HA transport."""
import json
from pathlib import Path
import tempfile
import unittest

import house_control as h
import inertia
from test_boost_fixtures import (
    CIRCUIT_MODE, ROOM_A, ROOM_B, Fake, T, advance, iso, put_flow_proof, snapshot,
    use_synthetic_entities,
)


class LinkedServiceFake(Fake):
    """Attach the simulated service identity as well as the returned HA context ID."""

    def apply(self, rows, now):
        super().apply(rows, now)
        for entity in h.refs_for(self.actions[-1][0]):
            rows[entity]["context"]["user_id"] = "simulated-service"


class BoostIntegrationTest(unittest.TestCase):
    def setUp(self):
        use_synthetic_entities(self)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "house_control.json"
        self.transport = Fake()

    def begin_day(self, day, enabled=True, *, minute_offset=0):
        self.start_time = T + day * 86400 + minute_offset * 60
        self.rows = snapshot(self.start_time - 15 * 60)
        # Native C stays in its continuous day regime during the comparison.
        self.rows[CIRCUIT_MODE]["state"] = "PERM JOUR"
        self.rows[h.PROOF]["attributes"]["zone_c_native_regime"] = "day"
        self.coordinator = h.Coordinator(self.path, self.transport, enabled=enabled)

    def poll(self, minute, *, stale_room=None, reread=None):
        now = self.start_time + minute * 60
        advance(self.rows, now)
        self.rows[h.WILO + "compteur_vie_module"]["state"] = str(25000 + int(now) // 60)
        put_flow_proof(self.rows, now, int(now))
        if stale_room:
            self.rows[stale_room].update(last_reported=iso(now - 3600), last_updated=iso(now - 3600))
        hourly = [{"t": now + 1800, "temp": 4.5, "ghi": 80}]
        clean = {
            "sun.sun": {"q": "ok", "age": 0, "a": {"elevation": 22, "azimuth": 180}},
            inertia.WX: {"q": "ok", "a": {"issued": now, "hourly": hourly}},
        }
        count = len(self.transport.actions)
        reply = self.coordinator.step(self.rows, clean, now, reread=reread)
        self.assertIsNone(reply["error"])
        if len(self.transport.actions) > count:
            self.assertEqual(len(self.transport.actions), count + 1)
            self.transport.apply(self.rows, now)
        return reply

    def warm_up(self, *rooms):
        for eid in rooms:
            self.rows[eid]["attributes"].update(current_temperature=20.3, hvac_action="idle")
        for minute in range(-12, 0):
            self.poll(minute)

    def start_recovery(self, *, scheduled=False):
        attrs = self.rows[ROOM_A]["attributes"]
        if scheduled:
            attrs.update(schedule={d: ["12:00-22:00"] for d in h.DAYS},
                         away_setpoint=17.0, temperature=17.0)
        self.warm_up(ROOM_A)
        if scheduled:
            attrs["temperature"] = attrs["at_home_setpoint"]
            self.rows[ROOM_A].update(last_updated=iso(self.start_time), context={"id": "native-program"})
        attrs["hvac_action"] = "heating"

    def recovery(self, day, enabled, *, curve="to_goal", scheduled=False, restart_at=None):
        self.begin_day(day, enabled)
        self.start_recovery(scheduled=scheduled)
        start = len(self.transport.actions)
        first_policy = None
        written_at = []
        # The available water, initial deficit and local program stay constant.
        # Each synthetic curve changes the observed room response only.
        for minute in range(125):
            if minute == restart_at:
                self.coordinator = h.Coordinator(self.path, self.transport, enabled=enabled)
            temperature = min(21.5, 20.3 + .045 * minute)
            if curve == "overshoot":
                temperature += min(.8, .04 * max(0, minute - 27))
            elif curve == "late_peak":
                # Peak at minute 80, between the return +30 and +90 readings.
                if 55 < minute <= 80:
                    temperature += (minute - 55) * .032
                elif minute > 80:
                    temperature += max(0., .8 - (minute - 80) * .02)
            elif curve == "little_native_heat":
                temperature = min(20.4, 20.3 + .005 * minute)
            elif curve == "partial_boost_heat":
                temperature = min(21.2, 20.3 + .035 * minute)
            self.rows[ROOM_A]["attributes"].update(
                current_temperature=round(temperature, 2),
                hvac_action="heating" if temperature < 21.5 else "idle",
            )
            previous_count = len(self.transport.actions)
            decision = self.poll(minute)["decision"]
            if len(self.transport.actions) != previous_count:
                written_at.append(minute)
            if minute == 0:
                first_policy = decision.get("boost_policies", {}).get(ROOM_A)
        self.assertEqual(self.transport.actions[start:],
                         [(ROOM_A, 22.0, 21.5), (ROOM_A, 21.5, 21.5)] if enabled else [])
        if enabled:
            self.assertEqual(written_at, [0, first_policy["minutes"] - 1])
        return first_policy

    def collect_two_pairs(self, *, native_curve="to_goal", boost_curve="to_goal", scheduled=False):
        for day in (0, 1):
            self.recovery(day, enabled=False, curve=native_curve, scheduled=scheduled)
        for day in (4, 5):
            self.recovery(day, enabled=True, curve=boost_curve, scheduled=scheduled)

    def test_native_recoveries_change_only_the_trained_room_after_restart(self):
        self.collect_two_pairs()
        history = json.loads(self.path.read_text())["boost_episodes"]
        room_episodes = [episode for episode in history
                   if episode["complete"] and episode["context"]["zone"] == ROOM_A]
        self.assertCountEqual([episode["kind"] for episode in room_episodes],
                              ["native", "native", "boost", "boost"])
        self.assertEqual({e["context"]["trigger"] for e in room_episodes}, {"reprise_demande"})

        self.begin_day(6)
        self.warm_up(ROOM_A, ROOM_B)
        issued = len(self.transport.actions)
        self.rows[ROOM_A]["attributes"]["hvac_action"] = "heating"
        decision = self.poll(0)["decision"]
        policy = decision["boost_policies"][ROOM_A]
        self.assertEqual((policy["action"], policy["pairs"]), ("avoid", 2))
        self.assertEqual(self.transport.actions[issued:], [])
        self.rows[ROOM_B]["attributes"].update(current_temperature=20.4, hvac_action="heating")
        decision = self.poll(1)["decision"]
        self.assertEqual(decision["boost_policies"][ROOM_B]["pairs"], 0)
        self.assertEqual(self.transport.actions[issued:], [(ROOM_B, 22.0, 21.5)])

    def test_repeated_extra_overshoot_shortens_the_next_actual_command(self):
        self.collect_two_pairs(boost_curve="overshoot")

        self.begin_day(6)
        self.warm_up(ROOM_A)
        self.rows[ROOM_A]["attributes"]["hvac_action"] = "heating"
        decision = self.poll(0)["decision"]
        policy = decision["boost_policies"][ROOM_A]
        self.assertEqual((policy["action"], policy["minutes"], policy["pairs"]),
                         ("shorten", 18, 2))
        self.assertEqual(self.transport.actions[-1], (ROOM_A, 22.0, 21.5))
        earlier = len(self.transport.actions)
        for minute in range(1, 17):
            self.poll(minute)
        self.assertEqual(len(self.transport.actions), earlier)
        self.poll(17)
        self.assertEqual(self.transport.actions[earlier:], [(ROOM_A, 21.5, 21.5)])
        self.assertEqual(self.poll(18)["session"]["phase"], "idle")

    def test_late_peak_at_constant_goal_is_compared_with_native_demand_recoveries(self):
        # The two replays differ only in the shape of their native controls.
        cases = (
            ("late_peak", 21.7, .8, "sans_benefice_mesurable", "benefice_non_mesurable_repete", "avoid", 0),
            ("to_goal", 21.5, 0., "depassement_observe", "depassement_supplementaire_repete", "shorten", 18),
        )
        for native_curve, native_90, native_peak, result, reason, action, minutes in cases:
            with self.subTest(native_curve=native_curve):
                self.path = self.path.with_name(f"{native_curve}.json")
                self.transport = Fake()
                self.collect_two_pairs(native_curve=native_curve, boost_curve="late_peak")
                journal = json.loads(self.path.read_text())
                episodes = [e for e in journal["boost_episodes"] if e["complete"]]
                self.assertCountEqual([e["kind"] for e in episodes], ["native", "native", "boost", "boost"])
                for episode in episodes:
                    self.assertEqual(episode["context"]["trigger"], "reprise_demande")
                    self.assertEqual(episode["context"]["goal"], 21.5)
                evaluation = journal["last_boost_evaluation"]
                self.assertEqual((evaluation["result"], evaluation["reason"]),
                                 (result, "comparaison_native_appariee"))
                for arm, at_90, peak in (("boost", 21.7, .8), ("native", native_90, native_peak)):
                    measured = evaluation[arm]
                    self.assertAlmostEqual(measured["at_30"], 21.5)
                    self.assertAlmostEqual(measured["at_90"], at_90)
                    self.assertAlmostEqual(measured["post_overshoot"], peak)

                self.begin_day(6)
                self.start_recovery()
                issued = len(self.transport.actions)
                policy = self.poll(0)["decision"]["boost_policies"][ROOM_A]
                self.assertEqual((policy["action"], policy["minutes"], policy["reason"], policy["pairs"]),
                                 (action, minutes, reason, 2))
                self.assertEqual([e["result"] for e in policy["evidence"]], [result, result])
                for minute in range(1, 17):
                    self.poll(minute)
                expected = [] if action == "avoid" else [(ROOM_A, 22.0, 21.5)]
                self.assertEqual(self.transport.actions[issued:], expected)
                self.poll(17)
                if action == "shorten":
                    expected.append((ROOM_A, 21.5, 21.5))
                self.assertEqual(self.transport.actions[issued:], expected)

    def test_native_program_changes_are_paired_with_programmed_boosts(self):
        self.collect_two_pairs(scheduled=True)
        history = json.loads(self.path.read_text())["boost_episodes"]
        completed = [e for e in history if e["complete"] and e["context"]["zone"] == ROOM_A]
        self.assertCountEqual([e["kind"] for e in completed], ["native", "native", "boost", "boost"])
        self.assertEqual({e["context"]["trigger"] for e in completed}, {"reprise_programme"})
        self.begin_day(6)
        self.start_recovery(scheduled=True)
        before = list(self.transport.actions)
        policy = self.poll(0)["decision"]["boost_policies"][ROOM_A]
        self.assertEqual((policy["action"], policy["pairs"]), ("avoid", 2))
        self.assertEqual(self.transport.actions, before)

        # The same scheduled slot, setpoint and deficits recur after an idle
        # thermostat cycle, while the programmed rise has long since passed.
        self.begin_day(7, minute_offset=30)
        self.rows[ROOM_A]["attributes"].update(
            schedule={d: ["12:00-22:00"] for d in h.DAYS}, away_setpoint=17.0)
        self.start_recovery()
        policy = self.poll(0)["decision"]["boost_policies"][ROOM_A]
        self.assertEqual((policy["action"], policy["pairs"]), ("normal", 0))
        self.assertEqual(self.transport.actions[len(before):], [(ROOM_A, 22.0, 21.5)])

    def test_shorter_boosts_with_repeated_local_response_can_regain_two_minutes(self):
        for day in (0, 1, 4, 5):
            self.recovery(day, enabled=False, curve="little_native_heat")
        for day in (6, 7):
            self.recovery(day, enabled=True, curve="overshoot")
        for day in (8, 11):
            policy = self.recovery(day, enabled=True, curve="partial_boost_heat")
            self.assertEqual(policy["minutes"], 18)
        self.begin_day(12)
        self.start_recovery()
        issued = len(self.transport.actions)
        policy = self.poll(0)["decision"]["boost_policies"][ROOM_A]
        self.assertEqual((policy["action"], policy["minutes"], policy["pairs"]), ("lengthen", 20, 2))
        for minute in range(1, 19):
            self.poll(minute)
        self.assertEqual(self.transport.actions[issued:], [(ROOM_A, 22.0, 21.5)])
        self.poll(19)
        self.assertEqual(self.transport.actions[issued:],
                         [(ROOM_A, 22.0, 21.5), (ROOM_A, 21.5, 21.5)])

    def test_restart_during_avoided_demand_holds_then_releases_on_new_unmatched_cycle(self):
        self.collect_two_pairs()
        self.begin_day(6)
        self.start_recovery()
        issued = len(self.transport.actions)
        self.assertEqual(self.poll(0)["decision"]["boost_policies"][ROOM_A]["action"], "avoid")
        self.coordinator = h.Coordinator(self.path, self.transport, enabled=True)
        for minute in range(1, 6):
            self.poll(minute)
        self.assertEqual(self.transport.actions[issued:], [])

        attrs = self.rows[ROOM_A]["attributes"]
        attrs.update(hvac_action="idle", current_temperature=19.8)
        for minute in range(6, 15):
            self.poll(minute)
        attrs["hvac_action"] = "heating"
        policy = self.poll(15)["decision"]["boost_policies"][ROOM_A]
        self.assertEqual((policy["action"], policy["pairs"]), ("normal", 0))
        self.assertEqual(self.transport.actions[issued:], [(ROOM_A, 22.0, 21.5)])

    def test_restart_before_dispatch_keeps_the_learned_shorter_duration(self):
        self.collect_two_pairs(boost_curve="overshoot")
        self.begin_day(6)
        self.start_recovery()
        issued = len(self.transport.actions)
        self.transport.bus = False
        policy = self.poll(0)["decision"]["boost_policies"][ROOM_A]
        self.assertEqual((policy["action"], policy["minutes"]), ("shorten", 18))
        self.assertEqual(self.transport.actions[issued:], [])
        self.coordinator = h.Coordinator(self.path, self.transport, enabled=True)
        self.poll(1)
        self.transport.bus = True
        self.poll(2)
        self.assertEqual(self.transport.actions[issued:], [(ROOM_A, 22.0, 21.5)])
        for minute in range(3, 19):
            self.poll(minute)
        self.assertEqual(len(self.transport.actions), issued + 1)
        self.poll(19)
        self.assertEqual(self.transport.actions[issued:],
                         [(ROOM_A, 22.0, 21.5), (ROOM_A, 21.5, 21.5)])

    def test_restart_during_follow_up_preserves_completed_native_and_never_reissues(self):
        self.recovery(0, enabled=False)
        completed = json.loads(self.path.read_text())["boost_episodes"]
        self.recovery(1, enabled=True, restart_at=45)
        journal = json.loads(self.path.read_text())
        self.assertEqual(journal["phase"], "idle")
        self.assertEqual(self.rows[ROOM_A]["attributes"]["temperature"], 21.5)
        self.assertTrue(completed)
        self.assertEqual([e for e in journal["boost_episodes"] if e["complete"]], completed)
        interrupted = [e for e in journal["boost_episodes"] if e["kind"] == "boost"]
        self.assertEqual(len(interrupted), 1)
        self.assertFalse(interrupted[0]["complete"])
        self.assertEqual(interrupted[0]["reason"], "redemarrage_observation_interrompue")

    def test_stale_room_and_manual_final_read_do_not_issue_a_command(self):
        self.begin_day(0)
        self.warm_up(ROOM_A)
        self.rows[ROOM_A]["attributes"]["hvac_action"] = "heating"
        self.poll(0, stale_room=ROOM_A)
        self.assertEqual(self.transport.actions, [])

        def manual():
            self.rows[h.DANFOSS[ROOM_A]]["state"] = "manual"
            return self.rows

        self.poll(1, reread=manual)
        self.assertEqual(self.rows[h.DANFOSS[ROOM_A]]["state"], "manual")
        self.assertEqual(self.transport.actions, [])

    def test_manual_override_after_confirmation_ends_measurement_and_keeps_user_target(self):
        self.begin_day(0)
        self.start_recovery()
        self.poll(0)
        self.assertEqual(self.poll(1)["session"]["phase"], "active")
        row = self.rows[ROOM_A]
        row.update(context={"id": "manual-change", "user_id": "simulated-occupant"},
                   last_updated=iso(self.start_time + 120))
        row["attributes"]["temperature"] = 23.0
        for minute in range(2, 125):
            self.poll(minute)
        self.assertEqual(row["attributes"]["temperature"], 23.0)
        self.assertEqual(self.transport.actions, [(ROOM_A, 22.0, 21.5)])
        history = json.loads(self.path.read_text())["boost_episodes"]
        attempts = [e for e in history if e["kind"] == "boost"]
        self.assertEqual(len(attempts), 1)
        self.assertFalse(attempts[0]["complete"])

    def test_return_owned_by_service_preserves_observation_until_ninety_minutes(self):
        self.transport = LinkedServiceFake()
        self.recovery(0, enabled=True)
        history = json.loads(self.path.read_text())["boost_episodes"]
        attempts = [e for e in history if e["kind"] == "boost"]
        self.assertEqual(len(attempts), 1)
        self.assertTrue(attempts[0]["complete"])
        self.assertGreaterEqual(attempts[0]["end"] - attempts[0]["returned_at"], 90 * 60)

    def test_unrelated_user_context_at_original_target_is_not_a_confirmed_return(self):
        self.transport = LinkedServiceFake()
        self.begin_day(0)
        self.start_recovery()
        for minute in range(20):
            self.poll(minute)
        self.assertEqual(self.transport.actions, [(ROOM_A, 22.0, 21.5), (ROOM_A, 21.5, 21.5)])
        self.assertEqual(self.rows[ROOM_A]["attributes"]["temperature"], 21.5)
        self.rows[ROOM_A]["attributes"].update(current_temperature=21.5, hvac_action="idle")
        self.rows[ROOM_A].update(context={"id": "external-return", "user_id": "simulated-occupant"},
                                  last_updated=iso(self.start_time + 20 * 60))
        for minute in range(20, 125):
            self.poll(minute)
        self.assertEqual(len(self.transport.actions), 2)
        history = json.loads(self.path.read_text())["boost_episodes"]
        attempts = [e for e in history if e["kind"] == "boost"]
        self.assertEqual(len(attempts), 1)
        self.assertFalse(attempts[0]["complete"])
