"""Small Ingress interface; requests can never name an entity or a temperature."""
from hmac import compare_digest
import json
from pathlib import Path
from secrets import token_urlsafe

INGRESS_PEER = "172.30.32.2"
PAGE = Path(__file__).with_name("supervised.html")
MAX_BODY = 256

class SupervisedWeb:
    def __init__(self, runner=None):
        self.runner = runner
        self._csrf = token_urlsafe(32)

    @staticmethod
    def _peer(handler):
        # Trust the socket peer only, never a forwarded header.
        return (handler.client_address or ("",))[0] == INGRESS_PEER

    @staticmethod
    def _send(handler, code, payload, kind="application/json; charset=utf-8"):
        if not isinstance(payload, bytes):
            payload = json.dumps(payload,ensure_ascii=False,allow_nan=False).encode("utf-8")
        handler.send_response(code)
        handler.send_header("Content-Type",kind)
        handler.send_header("X-Content-Type-Options","nosniff")
        handler.send_header("Cache-Control","no-store")
        handler.send_header("Referrer-Policy","no-referrer")
        handler.send_header("Content-Security-Policy","default-src 'none'; script-src 'unsafe-inline'; connect-src 'self'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'")
        handler.send_header("Content-Length",str(len(payload)))
        handler.end_headers()
        handler.wfile.write(payload)

    def serve_get(self, handler, path):
        if not self._peer(handler):
            self._send(handler,403,{"status":"ingress_required"})
            return
        if path=="/pilot":
            self._send(handler,200,PAGE.read_bytes(),"text/html; charset=utf-8")
        else:
            status=self.runner.view() if self.runner else {"status":"disabled","enabled":False}
            self._send(handler,200,{"session":status,"csrf":self._csrf})

    def serve_post(self, handler):
        if not self._peer(handler) or not compare_digest(handler.headers.get("X-IA-Pilot-CSRF",""),self._csrf):
            self._send(handler,403,{"status":"ingress_and_token_required"})
            return
        if self.runner is None:
            self._send(handler,403,{"status":"disabled"})
            return
        if handler.headers.get("Content-Type","").split(";")[0].strip()!="application/json":
            self._send(handler,415,{"status":"json_required"})
            return
        try:
            n=int(handler.headers.get("Content-Length","0"))
            if not 0<n<=MAX_BODY:
                raise ValueError
            handler.connection.settimeout(4)
            payload=json.loads(handler.rfile.read(n))
            if not isinstance(payload,dict) or payload.get("action") not in ("start","restore","ack","confirm_restore"):
                raise ValueError
            action=payload["action"]
            consent=action in ("start","confirm_restore")
            scoped=action!="start"
            expected={"action"} | ({"accept_manual_fallback"} if consent else set()) | ({"session_id"} if scoped else set())
            if set(payload)!=expected or (consent and payload["accept_manual_fallback"] is not True):
                raise ValueError
            if scoped and (not isinstance(payload["session_id"],str) or not 1<=len(payload["session_id"])<=64 or not payload["session_id"].isascii()):
                raise ValueError
        except (OSError,ValueError,TypeError):
            self._send(handler,400,{"status":"invalid_request"})
            return
        try:
            result=self.runner.action(payload["action"],accept_manual_fallback=payload.get("accept_manual_fallback") is True,session_id=payload.get("session_id"))
        except Exception:
            self._send(handler,503,{"status":"runner_unavailable_check_local"})
            return
        self._send(handler,409 if result.get("status")=="stale_session" else 200,result)
