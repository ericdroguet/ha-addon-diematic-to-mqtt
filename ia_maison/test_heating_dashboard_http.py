"""Exercise both read-only journal views through the add-on's actual Ingress handler."""
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import app
import heating_dashboard_http
import heating_history
import heating_journal


class HeatingIngressTest(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(app, "DATA", self.data))
        self.enterContext(patch.object(app.urllib.request, "urlopen", side_effect=AssertionError("unexpected HA read")))
        self.enterContext(patch.object(app, "atomic_json", side_effect=AssertionError("unexpected state write")))
        self.enterContext(patch.object(app.HouseBackend, "write", side_effect=AssertionError("unexpected room command")))
        self.enterContext(patch.object(app.HouseBackend, "write_circuit", side_effect=AssertionError("unexpected C command")))
        self.server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        worker = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 3)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, path, method="GET"):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        try:
            connection.request(method, path)
            response = connection.getresponse()
            return response.status, response.getheader("Content-Type"), response.read()
        finally:
            connection.close()

    def test_ingress_links_and_local_empty_state(self):
        status, _, body = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn(b'href="./chauffage?mode=local"', body)
        self.assertIn(b'href="./chauffage?mode=replay"', body)
        status, mime, raw = self.request("/api/v3/heating-journal")
        self.assertEqual((status, mime), (200, heating_dashboard_http.JSON))
        local = json.loads(raw)
        self.assertEqual((local["mode"], local["timeline"]), ("local", []))
        self.assertEqual(list(self.data.iterdir()), [])
        status, mime, html = self.request("/chauffage?mode=local")
        self.assertEqual((status, mime), (200, heating_dashboard_http.HTML))
        self.assertIn(b"<html", html.lower())

    def test_replay_at_a_historical_instant_excludes_later_events(self):
        url = "/api/v3/heating-journal?mode=replay"
        status, _, body = self.request(url)
        self.assertEqual(status, 200)
        replay = json.loads(body)
        self.assertEqual(replay["mode"], "replay")
        stamps = sorted({heating_journal.timestamp(item["at"]) for item in replay["timeline"]})
        self.assertGreaterEqual(len(stamps), 2)
        status, _, body = self.request(url + "&at=" + str(stamps[0]))
        self.assertEqual(status, 200)
        past = json.loads(body)
        self.assertEqual(heating_journal.timestamp(past["as_of"]), stamps[0])
        self.assertTrue(past["timeline"])
        self.assertTrue(all(heating_journal.timestamp(item["at"]) <= stamps[0] for item in past["timeline"]))
        status, mime, html = self.request("/chauffage?mode=replay&at=" + str(stamps[0]))
        self.assertEqual((status, mime), (200, heating_dashboard_http.HTML))
        self.assertIn(b"<html", html.lower())

    def test_local_journal_is_projected_without_private_fields_or_writes(self):
        journal = self.data / "house_control.json"
        local = {"schema_version": 1, "mode": "local", "events": [
            {"at": 500, "origin": "derived", "decision": {"action": "hold", "reason": "essai_en_cours"}}]}
        journal.write_text(json.dumps({"schema": 1, "receipt": "private-test-only",
                                       "heating_journal_v3": local}), encoding="utf-8")
        before = journal.read_bytes()
        end = max(heating_journal.timestamp(e["at"]) for e in local["events"])
        status, _, body = self.request("/api/v3/heating-journal?mode=local&at=" + str(end))
        self.assertEqual(status, 200)
        response = json.loads(body)
        self.assertEqual(response["mode"], "local")
        self.assertEqual(response["timeline"], heating_journal.project(local, mode="local", as_of=end)["timeline"])
        self.assertTrue(response["timeline"])
        self.assertNotIn(b"private-test-only", body)
        self.assertEqual(journal.read_bytes(), before)

    def test_replay_marked_events_cannot_appear_as_live_when_loaded_from_legacy_storage(self):
        journal = self.data / "house_control.json"
        replay = json.loads(heating_dashboard_http.REPLAY_FILE.read_text(encoding="utf-8"))
        journal.write_text(json.dumps({"heating_journal_v3": replay}), encoding="utf-8")
        status, _, body = self.request("/api/v3/heating-journal?mode=local")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["timeline"], [])

    def test_sqlite_precedes_legacy_file_and_remains_read_only_at_an_earlier_date(self):
        database = self.data / "heating_journal_v3.sqlite3"
        event = {"at": 100, "decision": {"action": "hold", "reason": "test"}, "origin": "derived"}
        heating_history.record(database, event)
        legacy = self.data / "house_control.json"
        legacy.write_bytes(b"{")
        original = database.read_bytes()
        status, _, body = self.request("/api/v3/heating-journal?mode=local&at=100")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["decision"]["action"], "hold")
        status, _, body = self.request("/api/v3/heating-journal?mode=local&at=99")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["timeline"], [])
        self.assertEqual(database.read_bytes(), original)
        self.assertEqual(legacy.read_bytes(), b"{")

    def test_invalid_input_corrupt_journal_and_write_methods(self):
        path = "/api/v3/heating-journal"
        for query in ("?mode=other", "?mode=local&mode=replay", "?at=bad", "?at=nan", "?file=other"):
            with self.subTest(query=query):
                self.assertEqual(self.request(path + query)[0], 400)
        journal = self.data / "house_control.json"
        journal.write_bytes(b"{")
        self.assertEqual(self.request(path + "?mode=local")[0], 503)
        self.assertEqual(self.request(path, "POST")[0], 404)
        self.assertEqual(self.request("/chauffage", "POST")[0], 404)
        self.assertEqual(journal.read_bytes(), b"{")
