import io
import json
import unittest
from supervised_web import SupervisedWeb, INGRESS_PEER

class StubHandler:
    def __init__(self, path="/api/supervised", ip=INGRESS_PEER, data=None, headers=None):
        self.path=path
        self.client_address=(ip,40000)
        self.wfile=io.BytesIO()
        data=json.dumps(data).encode() if data is not None else b""
        self.rfile=io.BytesIO(data)
        self.headers={"Content-Type":"application/json","Content-Length":str(len(data)),**(headers or {})}
        self.connection=self
        self.code=None
    def send_response(self,status):self.code=status
    def send_header(self,*args):pass
    def end_headers(self):pass
    def settimeout(self,*args):pass

class StubRunner:
    def __init__(self):self.actions=[]
    def view(self):return {"status":"idle","can_start":True}
    def action(self,key,accept_manual_fallback=False,session_id=None):
        if key!="start" and session_id!="current":return {"status":"stale_session"}
        self.actions.append(key)
        return {"status":"recorded"}

class TestWeb(unittest.TestCase):
    def setUp(self):
        self.runner=StubRunner()
        self.web=SupervisedWeb(self.runner)

    def test_ingress_does_not_trust_forward_headers(self):
        h=StubHandler(ip="127.0.0.1",headers={"X-Forwarded-For":INGRESS_PEER})
        self.web.serve_get(h,"/api/supervised")
        self.assertEqual(h.code,403)
        self.assertNotIn(b"csrf",h.wfile.getvalue())

    def test_exact_intent_only(self):
        h=StubHandler()
        self.web.serve_get(h,"/api/supervised")
        csrf=json.loads(h.wfile.getvalue())["csrf"]
        for data,status in (({"action":"start","entity_id":"climate.other"},400),
                            ({"action":"start","temperature":26},400),
                            ({"action":"start"},400),
                            ({"action":"start","accept_manual_fallback":True},200)):
            target=StubHandler(data=data,headers={"X-IA-Pilot-CSRF":csrf})
            self.web.serve_post(target)
            self.assertEqual(target.code,status)
        self.assertEqual(self.runner.actions,["start"])

    def test_csrf_and_disabled_are_fail_closed(self):
        h=StubHandler(data={"action":"start"})
        self.web.serve_post(h)
        self.assertEqual(h.code,403)
        self.web.runner=None
        h=StubHandler(data={"action":"start"},headers={"X-IA-Pilot-CSRF":self.web._csrf})
        self.web.serve_post(h)
        self.assertEqual(h.code,403)
        self.assertEqual(self.runner.actions,[])

    def test_operator_restore_requires_explicit_confirmation(self):
        for data,status in (({"action":"confirm_restore"},400),
                            ({"action":"confirm_restore","accept_manual_fallback":False},400),
                            ({"action":"confirm_restore","accept_manual_fallback":True,"temperature":23},400),
                            ({"action":"confirm_restore","accept_manual_fallback":True},400),
                            ({"action":"confirm_restore","accept_manual_fallback":True,"session_id":"current"},200)):
            h=StubHandler(data=data,headers={"X-IA-Pilot-CSRF":self.web._csrf})
            self.web.serve_post(h)
            self.assertEqual(h.code,status)
        self.assertEqual(self.runner.actions,["confirm_restore"])

    def test_stale_session_http_409(self):
        for action in ("confirm_restore","restore","ack"):
            data={"action":action,"session_id":"older"}
            if action=="confirm_restore":data["accept_manual_fallback"]=True
            h=StubHandler(data=data,headers={"X-IA-Pilot-CSRF":self.web._csrf})
            self.web.serve_post(h)
            self.assertEqual(h.code,409)
            self.assertEqual(json.loads(h.wfile.getvalue())["status"],"stale_session")
        self.assertEqual(self.runner.actions,[])

    def test_invalid_or_missing_session_http_400(self):
        for sid in (None,"",12,[],"x"*65):
            h=StubHandler(data={"action":"restore","session_id":sid},headers={"X-IA-Pilot-CSRF":self.web._csrf})
            self.web.serve_post(h)
            self.assertEqual(h.code,400)
        self.assertEqual(self.runner.actions,[])
