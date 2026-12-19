"""Private, offline trial journal. One database per chronological replay."""
import json
import math
import sqlite3

import circuit_c


def timestamp(value):
    return type(value) in (float, int) and math.isfinite(value) and value > 0


class TrialMemory:
    """Only keep completed day trials from 23 to 22.5. Never infer a trial from a proposal."""

    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute("""CREATE TABLE IF NOT EXISTS trials (
            started REAL PRIMARY KEY, ended REAL NOT NULL, context TEXT NOT NULL,
            energy TEXT NOT NULL, reason TEXT, metrics TEXT NOT NULL)""")

    def close(self):
        self.db.close()

    def record(self, result, now):
        if not result or result.get("previous_value") != 23 or result.get("value") != 22.5:
            return
        context = result.get("context")
        energy = result.get("energy")
        if (not isinstance(context, dict) or context.get("regime") != "day"
                or energy not in ("non_concluant", "defavorable", "baisse_estimee", "gain_non_etabli")):
            return
        started = result.get("observation_at")
        ended = result.get("comparison_ended_at", result.get("at"))
        if (not timestamp(started) or not timestamp(ended) or not started <= ended <= now
                or energy == "non_concluant" and not result.get("comparison_ended_at")):
            return
        metrics = {k: result[k] for k in ("cycles_avant", "cycles_apres",
                   "confort_deficit_degres_heures", "water_step") if k in result}
        with self.db:
            self.db.execute("""INSERT INTO trials VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(started) DO NOTHING""",
                (started, ended, json.dumps(context, allow_nan=False), energy,
                 result.get("comparison_reason"), json.dumps(metrics, allow_nan=False)))

    def recall(self, context, now):
        rows = self.db.execute("""SELECT ended, context, energy, reason FROM trials
                               WHERE ended <= ? ORDER BY ended DESC, started DESC""", (now,))
        for ended, raw, energy, reason in rows:
            prior = json.loads(raw)
            if prior.keys() == context.keys() and circuit_c.comparable(prior, context):
                return dict(value=22.5, context=prior, comparison_ended_at=ended,
                            energy=energy, comparison_reason=reason)
        return None
