"""
test_errata.py — scores_detail.jsonl is append-only; runs found to be wrong
are listed in scores_detail_errata.json and excluded from analyses by
tools/detail_runs.py (Ray, 2026-11-17: the five empty-bar-window runs; 2026-12-17: the fourteen
without company revenue).

No pytest in this environment — plain script. Run: python test_errata.py
"""

import json
import tempfile
from pathlib import Path

from tools.detail_runs import load_runs, errata_run_ids


def test_errata_runs_are_excluded():
    with tempfile.TemporaryDirectory() as tmp:
        detail, errata = Path(tmp) / "d.jsonl", Path(tmp) / "e.json"
        detail.write_text("\n".join(json.dumps({"run_utc": f"2026-11-1{i}T00:00:00Z", "session": f"2026-11-1{i}"})
                                    for i in range(3)) + "\n")
        errata.write_text(json.dumps({"runs": [{"run_utc": "2026-11-11T00:00:00Z"}]}))
        kept = load_runs(str(detail), str(errata))
        assert [r["session"] for r in kept] == ["2026-11-10", "2026-11-12"], kept
        assert len(load_runs(str(detail), str(Path(tmp) / "none.json"))) == 3, "no errata file: nothing excluded"
        assert len(load_runs(str(detail), str(errata), include_errata=True)) == 3, "start times keep every run"
    print("PASS: errata runs are excluded, except where asked for")


def test_listed_runs_and_missing_sessions_match_the_stored_runs():
    """Every listed run exists; a session is listed as missing exactly when
    its last stored run (the one that counts) is an errata run."""
    runs = [json.loads(l) for l in open("scores_detail.jsonl", encoding="utf-8") if l.strip()]
    listed = errata_run_ids()
    stored = {r["run_utc"] for r in runs}
    assert len(listed) == 19 and listed <= stored, f"errata runs not in scores_detail.jsonl: {listed - stored}"
    last = {r["session"]: r["run_utc"] for r in runs}
    want = {s for s, run in last.items() if run in listed}
    got = set(json.load(open("scores_detail_errata.json", encoding="utf-8"))["missing_sessions"])
    assert got == want, f"missing_sessions {sorted(got)}, want {sorted(want)}"
    assert "2026-12-16" not in got, "Dec 16 has a corrected run"
    unmeasured = {r["run_utc"] for r in runs if not any(c["accel_measured"] for c in r["companies"])}
    assert unmeasured <= listed, f"a run without any measured company isn't listed: {unmeasured - listed}"
    print(f"PASS: all 19 listed runs exist; {len(got)} sessions without a valid run are listed as missing")


if __name__ == "__main__":
    test_errata_runs_are_excluded()
    test_listed_runs_and_missing_sessions_match_the_stored_runs()
    print("\nAll errata tests passed.")
