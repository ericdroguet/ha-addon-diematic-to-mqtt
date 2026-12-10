"""Offline import, diagnostics and reporting for the secondary-site ledger."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

from .ledger import Config, Ledger, instant


def read_json(path):
    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON field")
            result[key] = value
        return result

    return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique_keys)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, help="Secondary-site JSON configuration")
    parser.add_argument("--db", help="Private SQLite database")
    parser.add_argument("--as-of", help="Simulation clock with an explicit UTC offset")
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("import", "delivery", "diagnose"):
        actions.add_parser(name).add_argument("input", help="Normalized local JSON file")
    actions.add_parser("report")
    args = parser.parse_args(argv)
    if args.action != "diagnose" and not args.db:
        parser.error("--db is required for this action")
    try:
        config = Config(**read_json(args.config))
        now = instant(args.as_of) if args.as_of else datetime.now(timezone.utc)
        if args.action == "diagnose":
            with TemporaryDirectory() as tmp:
                trial = Ledger(Path(tmp) / "trial.sqlite", config)
                trial.import_history(**read_json(args.input), now=now)
                report = trial.report(now)
                coverage = report["stock_coverage"]
                result = {
                    "source_status": report["source_status"],
                    "declared_day_zone": config.day_zone,
                    "expected_since_anchor": coverage["expected_intervals"],
                    "paired_intervals": coverage["complete_intervals"],
                    "heating_intervals": coverage["heating_intervals"],
                    "dhw_intervals": coverage["dhw_intervals"],
                }
        else:
            ledger = Ledger(args.db, config, read_only=args.action == "report")
            if args.action == "import":
                ledger.import_history(**read_json(args.input), now=now)
                result = {"accepted": True}
            elif args.action == "delivery":
                ledger.add_delivery(**read_json(args.input), now=now)
                result = {"accepted": True}
            else:
                result = ledger.report(now)
        print(json.dumps(result, allow_nan=False))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, sqlite3.Error, OverflowError):
        print("Operation rejected. Check JSON format, the site binding, time intervals and file access.",
              file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
