"""Exercise the static dashboard through its public entry point with synthetic facts."""
import unittest
from html.parser import HTMLParser

from heating_dashboard_ui import page


START = "2035-02-03T08:00:00Z"
LATER = "2035-02-03T08:30:00Z"


class Markup(HTMLParser):
    def __init__(self, body):
        super().__init__()
        self.tags = []
        self.text = []
        self.feed(body.decode("utf-8"))

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def handle_data(self, data):
        self.text.append(data)

    def elements(self, tag):
        return [attrs for name, attrs in self.tags if name == tag]


def metric(value, unit, origin="measured", at=START):
    return {"value": value, "unit": unit, "origin": origin, "confidence": "high", "at": at}


def sample():
    return {
        "mode": "replay", "as_of": LATER,
        "decision": {"at": START, "room": "Zone démo", "action": "veto", "reason": "Écart de confort",
                     "first_veto": "Relevé incomplet", "resume_condition": "Attendre le prochain relevé",
                     "alternative": "Conserver la consigne", "confidence": "medium",
                     "observed_setting": metric(17, "°C"), "candidate_setting": metric(16.5, "°C", "derived")},
        "rooms": [{"room": "Zone démo", "temperature": {**metric(16.6, "°C"), "source": "room_probe", "clock": "last_reported"},
                   "target": metric(17, "°C"), "source_age_s": 1800, "comfort_margin": metric(-0.4, "°C", "derived"), "confidence": "low",
                   "local_demand": "idle", "inventory_passive": "confirmed_present", "passive_emission": "possible",
                   "inventory_verified_at": START, "circulation_inventory": "confirmed_absent", "circulation_emission": "unknown",
                   "circulation_verified_at": LATER}],
        "weather": {"measured_outside": metric(4.2, "°C"), "estimated_outside": metric(5, "°C", "estimated"),
                    "measured_ghi": metric(112, "W/m²"), "estimated_ghi": metric(118, "W/m²", "estimated")},
        "energy": {"deficit_degree_hours": metric(0.3, "°C·h", "derived"), "excess_degree_hours": metric(0, "°C·h", "derived"),
                   "observed_duration": metric(1800, "s", "derived"), "unknown_duration": metric(300, "s", "derived"),
                   "measured_litres": metric(1.2, "L")},
        "curves": [{"id": "room_temperature", "label": "Ambiance", "room": "Zone démo", "unit": "°C",
                    "points": [metric(16.4, "°C"), metric(None, "°C", at="2035-02-03T08:12:00Z"),
                               metric(16.6, "°C", at=LATER)]},
                   {"id": "room_target", "label": "Cible", "room": "Zone démo", "unit": "°C", "points": [metric(17, "°C")]},
                   {"id": "flow_temperature", "unit": "°C", "points": [metric(30, "°C"), metric(50, "°C", at=LATER)]},
                   {"id": "flow_target", "unit": "°C", "points": [metric(40, "°C", at="2035-02-03T08:15:00Z")]}],
        "timeline": [{"at": START, "action": "apply", "reason": "Relèvement", "origin": "derived"},
                     {"at": LATER, "action": "confirmed", "reason": "Relecture du circuit", "origin": "measured",
                      "confirmation": {"kind": "step", "status": "confirmed", "before_c": 16.5, "target_c": 17, "command_at": START}}],
    }


class HeatingDashboardPageTests(unittest.TestCase):
    def test_history_is_labeled_and_latest_local_view_has_refresh(self):
        view = dict(sample(), mode="local")
        self.assertIn("Actualiser", Markup(page(view)).text)
        historical = Markup(page(dict(view, historical=True)))
        self.assertIn("Historique · État à la date sélectionnée", historical.text)
        self.assertIn("Dernier état", historical.text)
        self.assertNotIn("Actualiser", historical.text)

    def test_reason_and_remaining_time_are_visible_outside_disclosures(self):
        note = "Cuisine 22,2 °C pour 21,5 °C · Séjour 21,9 °C pour 21,5 °C. Encore 8 min de tendance à confirmer."
        decision = dict(action="observe", reason="confirmation_tendance_c", explanation=note)
        body = page({"mode": "local", "decision": decision}).decode()
        self.assertIn(note, body.split("<details", 1)[0].replace("\xa0", " "))
        self.assertIn("Tendance à confirmer", body.split("<details", 1)[0])

    def test_mobile_layout_shows_decision_before_rooms_and_openable_details(self):
        html = page(sample()).decode()
        ids = [html.index('id="' + key + '"') for key in ("decision", "pieces", "journal", "analyse")]
        self.assertEqual(ids, sorted(ids))
        self.assertIn('<details class="room">', html)
        self.assertIn('<details id="analyse"', html)
        self.assertNotIn("<details open", html)
        self.assertNotIn("Pièce non renseignée", html)
        self.assertIn("Détails de la décision", html)
        self.assertIn("Dernier état", html)
        self.assertIn("./technique", html)

    def test_local_change_is_separate_from_circuit_and_thermal_effect(self):
        state = {"at": START, "action": "restored", "reason": "retour_confirme_dans_ha",
                 "room": "Séjour", "local": True, "before_c": 22, "target_c": 21.5,
                 "start_temp": 20.7, "end_temp": 21.2, "evaluation": "indetermine",
                 "explanation": "Le créneau a changé.", "alternative": "Maintenir le réglage de la pièce.",
                 "retry_after": LATER, "observed_setting": metric(23, "°C")}
        html = page({"mode": "local", "decision": state, "timeline": [state]}).decode()
        for fragment in ("Danfoss · Séjour", "Consigne · 22 → 21,5 °C", "Ambiance · 20,7 → 21,2 °C",
                         "Effet · Indéterminé", "Restitution confirmée", "Le créneau a changé.",
                         "Maintenir le réglage de la pièce.", "Nouvel examen possible"):
            self.assertEqual(html.count(fragment), 2)
        self.assertIn("23 °C", html)
        self.assertNotIn("Consigne envisagée", html)
        self.assertIn("09:30" if "· Paris" in html else "08:30", html)

    def test_proposal_or_pending_is_never_displayed_as_a_confirmation(self):
        for action, reason, label in (("propose", "intention_commande", "Modification proposée"),
                                      ("restore", "intention_retour", "Restitution prévue"),
                                      ("observe", "confirmation_commande_attendue", "Confirmation attendue"),
                                      ("observe", "confirmation_retour_attendue", "Retour à confirmer"),
                                      ("observe", "correction_locale_en_cours", "Correction en cours"),
                                      ("observe", "palier_circuit_en_cours", "Palier en cours")):
            with self.subTest(reason=reason):
                html = page({"decision": {"at": START, "action": action, "reason": reason}}).decode()
                self.assertIn(label, html)
                self.assertNotIn("Commande confirmée", html)
                self.assertNotIn("Restitution confirmée", html)
                self.assertNotIn(reason, html)

    def test_trend_minutes_remain_accessible_without_burying_a_command(self):
        trend = {"action": "observe", "reason": "confirmation_tendance_c"}
        rows = [dict(action="confirmed", reason="palier_circuit_confirme_modbus", at=START)]
        rows += [dict(trend, at=f"2035-02-03T08:0{n}:00Z", explanation=f"Encore {9-n} min") for n in range(1, 8)]
        document = Markup(page({"mode": "local", "timeline": rows}))
        text = " ".join(document.text)
        self.assertIn("Suivi de la tendance (6)", text)
        self.assertLess(text.index("Encore 2 min"), text.index("Suivi de la tendance (6)"))
        self.assertIn("Commande confirmée", text)
        self.assertNotIn("Événements précédents", text)
        self.assertEqual(len([a for a in document.elements("a") if "&at=" in a["href"]]), len(rows))

    def test_timeline_newest_first_and_clicking_uses_capture_time(self):
        rows = [{"at": START, "action": "hold", "explanation": "État précédent"} for _ in range(5)]
        rows.append({"at": LATER, "captured_at": "2035-02-03T08:30:04Z", "action": "confirmed",
                     "reason": "palier_circuit_confirme_modbus", "before_c": 23, "target_c": 22.5})
        document = Markup(page({"mode": "local", "timeline": rows}))
        text = " ".join(document.text)
        self.assertLess(text.index("23 → 22,5 °C"), text.index("État précédent"))
        self.assertIn("Événements précédents (1)", text)
        self.assertIn("./chauffage?mode=local&at=2054104204", [a["href"] for a in document.elements("a")])

    def test_extra_fields_are_plain_text_and_invalid_transition_numbers_are_ignored(self):
        hostile = '<img src=x onerror="alert(1)">'
        row = dict(local=True, action="propose", room=hostile, explanation=hostile, evaluation=hostile,
                   alternative=hostile, retry_after=hostile, before_c=True, target_c=19, start_temp=float("nan"), end_temp=20)
        document = Markup(page({"mode": "local", "decision": row, "timeline": [row]}))
        text = "".join(document.text)
        self.assertNotIn("→", text)
        self.assertNotIn("Nouvel examen", text)
        self.assertFalse(document.elements("img"))
        self.assertEqual(text.count(hostile), 8)

    def test_reference_wait_is_not_a_block_in_card_or_journal(self):
        view = sample()
        reason = "attente_reference_confort_eau_et_cycles"
        view["decision"].update(reason=reason, first_veto=reason, room=None, candidate_setting=None)
        view["timeline"] = [dict(at=START, action="veto", reason=reason)]
        html = page(view).decode()
        self.assertEqual(html.count("Évaluation en cours"), 2)
        for label in ("Premier veto", "Décision bloquée", "Pièce non renseignée", "Consigne envisagée"):
            self.assertNotIn(label, html)
        for label in ("Consigne observée", "17 °C", "45 minutes", "trois cycles"):
            self.assertIn(label, html)

    def test_real_veto_stays_visible(self):
        view = sample()
        view["decision"].update(reason="depart_c_ne_suit_pas_sa_consigne")
        view["timeline"] = [dict(at=START, action="veto", reason="source_ambiante_indisponible")]
        html = page(view).decode()
        self.assertEqual(html.count("Décision bloquée"), 2)
        self.assertIn("Premier veto", html)
        self.assertNotIn("Évaluation en cours", html)

    def test_renders_decision_receipt_provenance_and_passive_emission(self):
        document = Markup(page(sample()))
        text = " ".join(document.text)
        for expected in ("REJEU", "Relevé incomplet", "Attendre le prochain relevé", "Conserver la consigne",
                         "Circulation associée", "Absence de radiateur non piloté confirmée", "Inventaire vérifié le",
                         "Confiance moyenne", "Sonde d’ambiance", "Âge du relevé 1800 s", "dernier rapport", "Aucune demande de la tête", "Radiateur non piloté présent",
                         "Émission passive possible", "émission totale de la pièce inconnus", "-0,4 °C",
                         "Déficit de confort", "Dépassement de la cible", "0 °C·h", "1,2 L", "Volume estimé",
                         "Rayonnement mesuré", "112 W/m²", "Rayonnement estimé", "118 W/m²", "300 s",
                         "Commande émise", "Commande confirmée · 16,5 → 17 °C", "Valeur estimée"):
            self.assertIn(expected, text)
        links = [attrs["href"] for attrs in document.elements("a")]
        self.assertIn("./chauffage?mode=replay&at=2054102400", links)
        self.assertIn("./chauffage?mode=replay", links)
        self.assertTrue(all(href.startswith(("#", "./chauffage?mode=")) or href == "./technique" for href in links))
        self.assertFalse(any(name in ("script", "link", "img", "iframe", "form") for name, _ in document.tags))

    def test_charts_use_only_known_points_leave_gaps_and_offer_tables(self):
        document = Markup(page(sample()))
        self.assertEqual(len(document.elements("svg")), 2)
        self.assertEqual(len(document.elements("circle")), 4)
        self.assertEqual(len(document.elements("rect")), 2)
        self.assertEqual(len(document.elements("path")), 0)
        self.assertEqual(sum(text.startswith("Valeurs et sources (") for text in document.text), 2)
        self.assertIn("Courbes, météo et consommation", document.text)
        views = document.elements("svg")
        self.assertTrue(all(item["role"] == "img" for item in views))
        self.assertIn("Zone démo", views[0]["aria-label"])
        self.assertIn("Circuit C", views[1]["aria-label"])
        # Ambient and target share time and degree scales: target at 08:00 tops both ambient readings.
        self.assertEqual(document.elements("circle")[0]["cx"], "60.00")
        self.assertEqual(document.elements("rect")[0]["transform"], "rotate(45 60.00 32.00)")
        # Asynchronous target 40 °C at 08:15 sits exactly halfway between 30 and 50 °C / 08:00 and 08:30.
        self.assertEqual(document.elements("rect")[1]["transform"], "rotate(45 255.00 68.00)")
        self.assertTrue(all(item["scope"] in ("row", "col") for item in document.elements("th")))

    def test_reports_from_different_rooms_never_make_a_pair_and_explicit_gap_breaks_trace(self):
        fixture = sample()
        original = fixture["curves"][0]
        original["points"] = [metric(15, "°C"), metric(18, "°C", at="2035-02-03T08:09:00Z")]
        original["gaps"] = ["2035-02-03T08:04:00Z"]
        fixture["curves"][1]["room"] = "Autre zone"
        document = Markup(page(fixture))
        self.assertIn("Consigne · aucune valeur", "".join(document.text))
        self.assertEqual(len(document.elements("svg")), 3)
        self.assertNotIn("track-0", [p["class"].split()[-1] for p in document.elements("path")])
        del original["gaps"]
        continuous = Markup(page(fixture))
        self.assertEqual([p["class"] for p in continuous.elements("path")], ["line track-0"])

    def test_missing_measurements_never_become_zero_and_input_remains_text(self):
        payload = {"mode": "local", "decision": {"reason": '<svg onload="alert(1)">'},
                   "curves": [{"label": "Mesure absente", "points": [metric(False, "°C"), metric(float("nan"), "°C")]}]}
        document = Markup(page(payload))
        self.assertIn('<svg onload="alert(1)">', document.text)
        self.assertFalse(document.elements("svg"))
        self.assertIn("Aucune valeur horodatée.", document.text)
        self.assertIn("Inconnu", document.text)
        self.assertNotIn("0 L", document.text)
        self.assertFalse(any("REJEU" in value for value in document.text))
        self.assertIn("Aucune pièce renseignée dans le journal.", document.text)
        self.assertFalse(document.elements("time"))


if __name__ == "__main__":
    unittest.main()
