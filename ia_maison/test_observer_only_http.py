"""Contract of the isolated observer's ingress endpoint."""
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import threading
import unittest

import observer_only as standalone
import shadow_observation as obs


class ReadOnlyHTTPTest(unittest.TestCase):
    def test_only_status_and_page_are_published(self):
        with ThreadingHTTPServer(("127.0.0.1",0),standalone.ReadOnly) as server:
            server.current = standalone.snapshot(obs.unavailable())
            thread = threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                def request(method,path):
                    conn = HTTPConnection(*server.server_address,timeout=4)
                    try:
                        conn.request(method,path)
                        resp = conn.getresponse()
                        return resp.status, resp.read()
                    finally:
                        conn.close()

                code, html = request("GET","/")
                self.assertEqual(code,200)
                self.assertIn(b"./api/status",html)
                for url in ("/api/status","/health","/api/status/v2_observation"):
                    code, response = request("GET",url)
                    self.assertEqual(code,200)
                    self.assertIs(json.loads(response)["control"],False)
                for path in ("/api/supervised","/api/knowledge","/pilot","/api/services","/data/options.json"):
                    self.assertEqual(request("GET",path)[0],404)
                for method in ("POST","PUT","PATCH","DELETE"):
                    self.assertEqual(request(method,"/api/status")[0],501)
            finally:
                server.shutdown()
                thread.join(2)
