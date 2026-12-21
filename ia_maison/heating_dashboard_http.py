"""Read-only Ingress adapters for the decision journal."""
import json
import sqlite3
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import heating_dashboard_ui
import heating_history
import heating_journal


JSON = "application/json; charset=utf-8"
HTML = "text/html; charset=utf-8"
REPLAY_FILE = Path(__file__).with_name("heating_replay.json")


def json_response(status, document):
    return status, json.dumps(document, ensure_ascii=False, allow_nan=False).encode("utf-8"), JSON


def read_journal(path):
    with path.open("r", encoding="utf-8") as stream:
        data = json.load(stream)
    if not isinstance(data, dict):
        raise ValueError("Objet JSON attendu")
    return data


def get_journal(target, data_dir, now):
    """All inputs address a fixed local file. GET never advances the journal."""
    url = urlsplit(target)
    try:
        query = parse_qs(url.query, keep_blank_values=True, strict_parsing=True, max_num_fields=2)
        if any(key not in ("mode", "at") or len(values)!=1 for key, values in query.items()):
            raise ValueError
        mode = query.get("mode", ["local"])[0]
        if mode not in ("local", "replay"):
            raise ValueError
        as_of = None
        if "at" in query:
            value = query["at"][0]
            try:
                value = float(value)
            except ValueError:
                pass
            as_of = heating_journal.timestamp(value)
            if as_of is None:
                raise ValueError
    except (ValueError, OverflowError, OSError):
        return json_response(400, {"error": "Mode ou instant de lecture invalide."})

    try:
        if mode == "replay":
            journal = read_journal(REPLAY_FILE)
            if as_of is None:
                stamps = (heating_journal.timestamp(event.get("at")) for event in journal.get("events", [])
                          if isinstance(event, dict))
                as_of = max((t for t in stamps if t is not None), default=now)
        else:
            journal = heating_history.local_events(data_dir / "heating_journal_v3.sqlite3",
                                                   as_of=now if as_of is None else as_of)
            if journal is None:
                try:
                    candidate = read_journal(data_dir / "house_control.json")
                except FileNotFoundError:
                    journal = {"schema_version": 1, "events": []}
                else:
                    journal = heating_journal.from_candidate(candidate)
        snapshot = heating_journal.project(journal, mode=mode, as_of=now if as_of is None else as_of)
    except (OSError, ValueError, TypeError, sqlite3.Error):
        return json_response(503, {"mode": mode, "error": "Journal indisponible ou illisible."})
    if url.path == "/chauffage":
        if "at" in query:
            snapshot["historical"] = True
        return 200, heating_dashboard_ui.page(snapshot), HTML
    return json_response(200, snapshot)
