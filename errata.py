"""
errata.py — the runs and sessions in scores_detail_errata.json, for the
pipeline (tools/detail_runs.py serves analyses).

scores_detail.jsonl and scores_history.json are never edited for a wrong run.
A session whose stored runs are all errata is listed in missing_sessions and
counts as missing: left out of colour confirmation, a gap in the heat trail,
never the baseline for a comparison (Ray, 2026-12-17).

No file means no errata; an unreadable one raises, so a run never silently
uses data known to be wrong.
"""

import json
from pathlib import Path

ERRATA_FILE = Path(__file__).resolve().parent / "scores_detail_errata.json"


def _load() -> dict:
    return json.loads(ERRATA_FILE.read_text(encoding="utf-8")) if ERRATA_FILE.exists() else {}


def run_ids() -> set:
    """run_utc of every errata run."""
    return {r["run_utc"] for r in _load().get("runs", [])}


def missing_sessions() -> dict:
    """{"YYYY-MM-DD": reason} for sessions left without a valid run."""
    return dict(_load().get("missing_sessions", {}))
