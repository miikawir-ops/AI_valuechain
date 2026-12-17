"""
test_missing_sessions.py — a session whose stored runs are all errata
(scores_detail_errata.json, missing_sessions) counts as missing everywhere
(Ray, 2026-12-17): left out of colour confirmation and named, a gap in the
heat trail, never the baseline for change badges, deltas or "What changed",
and no end to a track-record pick. Its stored entry stays in the file.

Root cause this guards against: the sessions of 2026-12-07 to 12-15 were
scored without company revenue, so the next valid session showed "+20.3 vs
Tue Dec 15" on HBM memory and the outage's "no company qualifies" ended the
running CEG pick.

No pytest in this environment — plain script. Run: python test_missing_sessions.py
"""

import json
import datetime
import tempfile
from pathlib import Path
from unittest.mock import patch

import changes
import main
import render
import track_record
from score_engine import METHOD_VERSION as M

D = datetime.date.fromisoformat
BAD = {"2026-12-14": "company revenue wasn't measured", "2026-12-15": "company revenue wasn't measured"}


def _entry(date, score, color):
    return {"date": date, "method": M, "time": "12:00", "scores": {"memory": {"score": score, "color": color, "ratings": {"MU": "A"}}}}


HISTORY = [_entry("2026-12-10", 56.0, "Orange"), _entry("2026-12-11", 57.0, "Orange"),
           _entry("2026-12-14", 38.8, "Green"), _entry("2026-12-15", 37.2, "Green")]


class _Errata:
    """The errata file replaced by one with BAD as its missing sessions."""
    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        p = Path(self.tmp.name)
        (p / "errata.json").write_text(json.dumps({"missing_sessions": BAD, "runs": [{"run_utc": "bad-1"}, {"run_utc": "bad-2"}]}))
        self.hist = p / "scores_history.json"
        self.hist.write_text(json.dumps(HISTORY))
        self.patches = [patch("errata.ERRATA_FILE", p / "errata.json"), patch("render.SCORES_HISTORY_FILE", str(self.hist)),
                        patch("main.SCORES_HISTORY_FILE", str(self.hist))]
        for x in self.patches:
            x.start()
        return self

    def __exit__(self, *a):
        for x in self.patches:
            x.stop()
        self.tmp.cleanup()


def test_confirmation_leaves_missing_sessions_out_and_names_them():
    sessions = [D(s) for s in ("2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15", "2026-12-16")]
    with _Errata():
        stored, missing = main._confirmation_window("memory", sessions, D("2026-12-16"))
    assert [s for s, _, _ in stored] == [D("2026-12-11")], stored
    assert missing == [D("2026-12-14"), D("2026-12-15")], missing
    print("PASS: colour confirmation leaves errata sessions out and names them as missing")


def test_change_badges_compare_with_the_last_valid_session():
    with _Errata():
        date, scores = render.get_yesterday_scores({}, D("2026-12-16"))
    assert date == "2026-12-11" and scores["memory"]["score"] == 57.0, (date, scores)
    print("PASS: deltas and change badges compare with the last valid session")


def test_heat_trail_shows_a_gap():
    scored = {"memory": {"best": {}}}
    with _Errata(), patch("render.datetime.datetime", wraps=datetime.datetime) as dt:
        dt.now.return_value = datetime.datetime(2026, 12, 17, 12, 0)
        js = json.loads(render._history_js_data(render.valid_scores_history(), scored))
    days = {d["date"]: d for d in js["days"]}
    assert days["2026-12-11"]["layers"]["memory"] == "Orange" and not days["2026-12-11"].get("excluded")
    for s in BAD:
        assert days[s]["layers"]["memory"] == "none" and days[s]["excluded"] == BAD[s], days[s]
    assert not days["2026-12-13"].get("excluded"), "a weekend isn't a missing session"
    src = open("render.py", encoding="utf-8").read()
    assert "day.excluded || HISTORY.layer_ids.some" in src, "the 7-day view must keep the gap column"
    print("PASS: the heat trail shows errata sessions as gaps, also in the 7-day view")


def test_the_stored_history_keeps_its_entries():
    scored = {"memory": {"best": {"score": 57.5, "color": "Orange"}, "all_tickers": []}}
    with _Errata() as e:
        render.save_scores_history(scored, D("2026-12-16"))
        dates = [x["date"] for x in json.loads(e.hist.read_text())]
    assert dates == ["2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15", "2026-12-16"], dates
    print("PASS: the errata sessions' stored entries stay in scores_history.json")


def _detail(path, rows):
    Path(path).write_text("\n".join(json.dumps({"session": s, "run_utc": r, "method": "m", "layers": {}, "companies": [],
                                                "signal": {"ticker": t, "close": None, "rule": "signal-v1"}})
                                    for s, r, t in rows) + "\n")


def test_what_changed_and_the_track_record_skip_errata_runs():
    with _Errata() as e:
        p = str(Path(e.tmp.name) / "detail.jsonl")
        _detail(p, [("2026-12-11", "ok-1", "CEG"), ("2026-12-14", "bad-1", None), ("2026-12-15", "bad-2", None),
                    ("2026-12-16", "ok-2", "CEG")])
        ch = changes.compute(p, D("2026-12-16"))
        assert ch["prev_session"] == "2026-12-11", ch
        eps = track_record._episodes(track_record._per_session([(s, t) for s, t, _ in track_record.current_method_runs(p)]))
    assert eps == [{"ticker": "CEG", "first": D("2026-12-11"), "last": D("2026-12-16")}], eps
    print("PASS: What changed compares with the last valid session; an errata run doesn't end a track-record pick")


def test_history_keeps_enough_sessions_for_the_heat_trail():
    """The 90-day heat trail spans about 64 sessions; the file kept 30."""
    scored = {"memory": {"best": {"score": 57.5, "color": "Orange"}, "all_tickers": []}}
    days = [D("2026-06-01") + datetime.timedelta(days=i) for i in range(140)]
    old = [_entry(d.isoformat(), 50.0, "Orange") for d in days if d.weekday() < 5]
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "h.json"
        p.write_text(json.dumps(old))
        with patch("render.SCORES_HISTORY_FILE", str(p)):
            render.save_scores_history(scored, D("2026-12-16"))
        kept = json.loads(p.read_text())
    assert len(kept) == 70 and kept[-1]["date"] == "2026-12-16", len(kept)
    print("PASS: the history keeps 70 sessions, enough for the 90-day heat trail")


def test_refilled_sessions_are_the_published_ones():
    """Refilled 2026-12-17: the stored scores equal each session's last valid
    run. Oct 23 was published under the old method and stays a gap."""
    from tools.detail_runs import load_runs
    last = {r["session"]: r for r in load_runs()}
    hist = {e["date"]: e for e in render.valid_scores_history()}
    assert "2026-10-23" not in hist, "published under the old method"
    for s, e in hist.items():
        if s < "2026-11-18" and s in last:
            got = {l: (v["score"], v["color"]) for l, v in e["scores"].items()}
            want = {l: (v["score"], v["color"]) for l, v in last[s]["layers"].items()}
            assert got == want, (s, got, want)
    print(f"PASS: {len(hist)} valid sessions stored from {min(hist)}; each equals its last valid run")


def test_dated_note_until_the_sessions_leave_the_trail():
    """The note stays while any of the sessions is in the 90-day heat trail."""
    note = render._errata_note_html
    html = note(D("2026-12-17"))
    assert "December 7–15, 2026:" in html and "company revenue wasn't measured" in html, html
    assert "excluded from the history" in html and "December 16" in html, html
    assert note(D("2027-03-14")) and not note(D("2027-03-15")), "Dec 15 is the trail's first day on Mar 14, gone on Mar 15"
    assert not note(D("2026-12-15")), "not before the outage ended"
    from test_regime_label import _render_page
    assert "{errata_note_html}" in open("render.py", encoding="utf-8").read() and _render_page()
    print("PASS: the dated note shows until the errata sessions leave the 90-day trail")


def test_an_unreadable_errata_file_fails_loudly():
    import errata
    with tempfile.TemporaryDirectory() as tmp:
        bad = Path(tmp) / "e.json"
        bad.write_text("{not json")
        with patch("errata.ERRATA_FILE", bad):
            try:
                errata.missing_sessions()
                raise AssertionError("an unreadable errata file was read as 'no errata'")
            except ValueError:
                pass
        with patch("errata.ERRATA_FILE", Path(tmp) / "none.json"):
            assert errata.missing_sessions() == {} and errata.run_ids() == set()
    print("PASS: an unreadable errata file raises; no file means no errata")


if __name__ == "__main__":
    import logging
    logging.disable(logging.CRITICAL)
    test_confirmation_leaves_missing_sessions_out_and_names_them()
    test_change_badges_compare_with_the_last_valid_session()
    test_heat_trail_shows_a_gap()
    test_the_stored_history_keeps_its_entries()
    test_what_changed_and_the_track_record_skip_errata_runs()
    test_history_keeps_enough_sessions_for_the_heat_trail()
    test_refilled_sessions_are_the_published_ones()
    test_dated_note_until_the_sessions_leave_the_trail()
    test_an_unreadable_errata_file_fails_loudly()
    print("\nAll missing-session tests passed.")
