"""
test_confirmation.py — an unconfirmed reading doesn't turn a layer Orange, Red
or Blue the same day: it keeps the colour the card showed last, until a
confirmed branch moves it. Red above 80 still moves at once, and a move into
the Green band isn't held (Green has no confirmed branch). Ported from
RayDar-DataCenter (ledger R102 D). Also: the card says when the leader floor
set the layer's score (RayDar-DataCenter 67de1a3).

Root cause this guards against: _confirmed_color's last line returned today's
raw colour for any unconfirmed score of 45 or more or below 25, so one day's
reading could change the colour the 3-day confirmation exists to protect.

No pytest in this environment — plain script. Run: python test_confirmation.py
"""

import json
import datetime
import tempfile
from pathlib import Path
from unittest.mock import patch

import main
import render
from score_engine import METHOD_VERSION as M

D = datetime.date.fromisoformat
SESSIONS = [D(s) for s in ("2026-11-09", "2026-11-10", "2026-11-11", "2026-11-12")]


def _colour(score, raw, recent):
    """recent: [(score, colour)] for the three sessions before."""
    hist = [{"date": s.isoformat(), "method": M, "scores": {"x": {"score": sc, "color": c}}}
            for s, (sc, c) in zip(SESSIONS, recent)]
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "h.json"
        p.write_text(json.dumps(hist))
        with patch("main.SCORES_HISTORY_FILE", str(p)):
            return main._confirmed_color(score, raw, "x", SESSIONS)


GREEN, BLUE, ORANGE = [(35, "Green")] * 3, [(20, "Blue")] * 3, [(50, "Orange")] * 3


def test_unconfirmed_readings_keep_the_last_colour():
    for score, raw, recent, want in [(50, "Orange", BLUE, "Blue"), (70, "Red", BLUE, "Blue"),
                                     (10, "Blue", ORANGE, "Orange"), (52, "Orange", [(38, "Blue"), (20, "Blue"), (22, "Blue")], "Blue")]:
        got, note = _colour(score, raw, recent)
        assert got == want, f"{recent[-1][1]} -> {raw} at {score}: shown {got}, want {want}"
        assert note == f"Kept {want} — today's score {score:.1f} isn't confirmed yet", note
    print("PASS: an unconfirmed Orange, Red or Blue reading keeps the colour shown last")


def test_designed_moves_still_happen():
    assert _colour(85, "Red", BLUE)[0] == "Red", "above 80 moves at once"
    assert _colour(50, "Orange", [(41, "Green")] * 3)[0] == "Orange", "confirmed Orange"
    assert _colour(20, "Blue", [(28, "Green")] * 3)[0] == "Blue", "confirmed Blue"
    assert _colour(70, "Red", [(58, "Orange")] * 3)[0] == "Red", "confirmed Red"
    assert _colour(31, "Green", ORANGE)[0] == "Green", "a move into the Green band isn't held"
    assert _colour(50, "Orange", [(35, "Green")])[0] == "Orange", "fewer than 2 sessions: today's colour"
    print("PASS: confirmed moves, Red above 80, moves into Green and the first sessions are unchanged")


def _stage(deltas):
    """stage_score for one layer; deltas: {ticker: (score, fund_delta)}."""
    def score(self, lid, t):
        s, d = deltas[t["ticker"]]
        return {"score": s, "color": "Green", "fund_delta": d, "status": "", "is_hype": False}
    with patch("score_engine.ScoreEngine.process_sector", score), patch("main._confirmed_color", side_effect=lambda s, c, *a: (c, "")):
        return main.stage_score({"infra": [{"ticker": t, "market_cap": 1e9} for t in deltas]}, {}, SESSIONS)


def test_the_card_names_the_leader_floor():
    floor = _stage({"SMCI": (54.9, 2.04), "CSCO": (30.0, 0.07)})
    assert floor["infra"]["weighted_score"] == 45.0 and floor["infra"]["leader_floor"] == "SMCI", floor["infra"].get("leader_floor")
    above = _stage({"SMCI": (70.0, 2.04), "CSCO": (40.0, 0.07)})
    assert above["infra"]["weighted_score"] == 55.0 and above["infra"]["leader_floor"] is None, "the floor didn't set this score"
    js = json.loads(render._chain_js_data(floor, {}, {}, SESSIONS[-1]))
    assert js[0]["floor"] == "SMCI", js[0].get("floor")
    assert "Score set by the leader floor (${{l.floor}})." in open("render.py", encoding="utf-8").read()
    print("PASS: the card says when the leader floor set the score, and names the company")


if __name__ == "__main__":
    import logging
    logging.disable(logging.CRITICAL)
    test_unconfirmed_readings_keep_the_last_colour()
    test_designed_moves_still_happen()
    test_the_card_names_the_leader_floor()
    print("\nAll confirmation tests passed.")
