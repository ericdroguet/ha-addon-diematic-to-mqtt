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
        self.assertIn("?mode=replay&at=2054102400", links)
        self.assertIn("?mode=replay", links)
        self.assertTrue(all(href.startswith(("#", "?")) for href in links))
        self.assertFalse(any(name in ("script", "link", "img", "iframe", "form") for name, _ in document.tags))

    def test_charts_use_only_known_points_leave_gaps_and_offer_tables(self):
        document = Markup(page(sample()))
        self.assertEqual(len(document.elements("svg")), 2)
        self.assertEqual(len(document.elements("circle")), 4)
        self.assertEqual(len(document.elements("rect")), 2)
        self.assertEqual(len(document.elements("path")), 0)
        self.assertEqual(len(document.elements("summary")), 3)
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
