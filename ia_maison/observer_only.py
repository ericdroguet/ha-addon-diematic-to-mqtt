"""Dedicated HA observer. No pilot, service transport, or shared control ledger."""
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import re
import shutil
import signal
import threading
import time
from urllib.request import Request

import app
import house_control as h
import hydraulic
import shadow_observation as obs
import weather_forecast
from supervised_transport import _safe_opener

PAGE = Path(__file__).with_name("observer_only.html")
OPTIONS = Path("/data/options.json")
LOG = logging.getLogger("ia_v2_observation")
PERMITTED = {"v2_observation_enabled", "circuit_c_schedule", "v2_secondary_rooms", "inhibited_boost_rooms"}


def index_rows(raw):
    return {row["entity_id"]:row for row in raw if row.get("entity_id")}


def acquire(token, opener):
    # The only two HA requests are cached states and (if needed) a read-only
    # template for publication times. Never pass an opener into the planner.
    def read(request, timeout):
        if (request.get_method(), request.full_url) not in (
                ("GET", h.ROOT+"/states"), ("POST", h.ROOT+"/template")):
            raise ValueError("unexpected HA request")
        return opener(request, timeout=timeout)

    req = Request(h.ROOT+"/states", headers={"Authorization":"Bearer "+token}, method="GET")
    with read(req, timeout=20) as response:
        if response.geturl() != req.full_url or response.getcode() != 200:
            raise OSError("HA state read failed")
        raw = json.load(response)
    if not isinstance(raw, list) or not raw:
        raise ValueError("missing HA states")
    h.refresh_room_reports(raw, time.time(), token, read, ambient_sources={h.SALON:h.SALON},
                           valeric_danfoss=True)
    return raw


def bridge_busy(proof):
    if not proof:
        return False  # Missing proof is assessed by the planner, never filled in.
    bridge = proof.get("zone_c_bridge") or {}
    guard = bridge.get("trial_guard") or {}
    return bool(proof.get("zone_c_owners") or bridge.get("state") not in (None, "ready")
                or guard.get("state") not in (None, "idle", "restored"))


def room_view(rows, now):
    result = {}
    for eid in h.DANFOSS:
        row = rows.get(eid, {})
        measured, stamp = h.icon_report(row, now)
        action = h.a(row).get("hvac_action")
        result[eid] = dict(measured=measured, target=h.setpoint(row,eid) if stamp is not None else None,
                           action=action if stamp is not None and action in ("heating","idle") else None,
                           age_s=round(now-stamp,1) if stamp is not None else None)
    return result


def snapshot(view, samples=0, cycles=0):
    return dict(control=False, version=app.APP_VERSION, v2_observation=view,
                samples=samples, cycles=cycles,
                clock_sources=dict(Counter(v.get("source","unknown")
                                   for v in view.get("publications",{}).values())))


class Monitor:
    def __init__(self, root, options, forecast=None):
        self.schedule = options.get("circuit_c_schedule", "")
        secondary = options.get("v2_secondary_rooms", [])
        inhibited = options.get("inhibited_boost_rooms", [])
        if (set(options) - PERMITTED or options.get("v2_observation_enabled") is not True
                or not re.fullmatch(r"schedule\.[a-z0-9_]+", self.schedule)
                or not isinstance(secondary, list) or not set(secondary) <= set(h.DANFOSS)-{h.SALON}
                or not isinstance(inhibited, list) or not set(inhibited) <= set(h.DANFOSS)):
            raise ValueError("invalid observer settings")
        self.profiles = {eid:{} for eid in h.DANFOSS}
        self.forecast = forecast
        self.tracker = hydraulic.Tracker()
        self.comparison = obs.Comparison(root, self.schedule, self.profiles, secondary, inhibited)
        self.samples = 0

    def close(self):
        self.comparison.close()

    def interrupt(self):
        self.tracker.reset()
        self.comparison.interrupt()

    def poll(self, raw, now):
        rows = index_rows(raw)
        clean = app.clean(raw, now)
        if not clean:
            raise ValueError("no measurements")
        for eid in (h.EVE,h.LEAD,h.FOLLOWER,app.VALERIC_EVE_PROBE,h.SALON_PROBE):
            clean.pop(eid, None)
        if h.VALERIC in clean:
            clean[h.VALERIC]["room_source"] = "danfoss_valeric"
        if self.forecast is not None:
            self.forecast.inject(clean,now)
        _, proof = h.modbus_proof(rows,now)
        busy = bridge_busy(proof)
        # No access to the primary coordinator's private ledger. In particular
        # never infer a permission, an intervention or an outcome from a setpoint.
        live = dict(busy=busy, phase="unknown", permit="unknown", validated=None,
                    reason="journal_du_pilote_separe")
        view = self.comparison.observe(now,rows,clean,self.tracker.cycles,live)
        view["rooms"] = room_view(rows,now)
        self.tracker.observe(now,clean,self.profiles,app.BOOT)
        self.samples += 1
        result = snapshot(view,self.samples,len(self.tracker.cycles))
        result["weather"] = (clean.get(weather_forecast.ENTITY) or {}).get("q","unavailable")
        return result


class ReadOnly(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        path = self.path.partition("?")[0]
        if path == "/":
            data = PAGE.read_bytes()
            mime = "text/html"
        elif path in ("/health", "/api/status", "/api/status/v2_observation"):
            current = self.server.current
            if path == "/api/status/v2_observation":
                current = current["v2_observation"]
            data = json.dumps(current, ensure_ascii=False, allow_nan=False).encode()
            mime = "application/json"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type",mime+"; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Security-Policy","default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; form-action 'none'; base-uri 'none'")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main():
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(message)s")
    stop = threading.Event()
    signal.signal(signal.SIGTERM,lambda *_:stop.set())
    options = json.loads(OPTIONS.read_text())
    with ThreadingHTTPServer(("0.0.0.0",8099), ReadOnly) as server:
        server.current = snapshot(obs.status("waiting","En attente de la première collecte."))
        threading.Thread(target=server.serve_forever,daemon=True).start()
        monitor = None
        try:
            if options.get("v2_observation_enabled") is not True:
                server.current = snapshot(dict(enabled=False,control=False,state="disabled",
                                               message="Observation désactivée."))
                stop.wait()
                return
            app.DATA.mkdir(parents=True,exist_ok=True)
            opener = _safe_opener()
            cache = weather_forecast.ForecastCache(app.DATA/"weather_forecast.json",app.atomic_json,
                                                    lambda:weather_forecast.fetch(opener))
            monitor = Monitor(app.DATA, options, cache)
            threading.Thread(target=cache.run,args=(stop,),daemon=True).start()
            LOG.info("Observation seule %s, collecte à 60 secondes", app.APP_VERSION)
            while not stop.is_set():
                start = time.monotonic()
                try:
                    if shutil.disk_usage(app.DATA).free < 5*1024**3:
                        raise OSError("disk reserve")
                    raw = acquire(os.environ["SUPERVISOR_TOKEN"], opener)
                    server.current = monitor.poll(raw,time.time())
                    result = server.current
                    LOG.info("Collecte %d, cycles %d, état %s",result["samples"],result["cycles"],
                             result["v2_observation"]["state"])
                except Exception as exc:
                    monitor.interrupt()
                    server.current = snapshot(obs.unavailable(),monitor.samples)
                    LOG.warning("Observation interrompue (%s)",type(exc).__name__)
                stop.wait(max(10,60-(time.monotonic()-start)))
        finally:
            stop.set()
            server.shutdown()
            if monitor:
                monitor.close()


if __name__ == "__main__":
    main()
