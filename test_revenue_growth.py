"""
test_revenue_growth.py — Revenue growth is year-over-year: a quarter against
the quarter ending ~a year earlier, matched by date. Acceleration (growth
delta) is the change in that YoY between the latest two quarters, so it
needs 6 quarters; with fewer it's unmeasured (None), never estimated.

Root cause: the old code took dropna() columns 0,1,2,3 as q0,q1,q4,q5, i.e.
compared the latest quarter with the one 2 quarters back. MU on 2026-10-24:
code "YoY" +204%, true YoY +346%. growth_prev fell back to info's
earningsGrowth (EPS growth, not revenue) when the 2-back quarter was missing.

No pytest in this environment — plain script. Run: python test_revenue_growth.py
"""

import math
from unittest.mock import patch

import pandas as pd

import fetch_market
from test_nan_handling import FIXED_END, _mock_ticker

NAN = float("nan")


def _hist():
    n = 70
    dates = pd.date_range(end=FIXED_END, periods=n, freq="D")
    return pd.DataFrame({"Close": [100.0 + i for i in range(n)], "Volume": [1_000_000.0] * n}, index=dates)


def _fetch(revenue: dict, _edgar: bool = False, _label: str = "Total Revenue", _extra: dict = None, **info):
    """revenue: {quarter_end: value in $bn}, newest first, as yfinance orders it.
    EDGAR is switched off (no network) unless _edgar=True, for tests that
    patch edgar._get themselves. _label names the revenue row; _extra adds
    other rows {label: {quarter_end: value}}."""
    mock = _mock_ticker(_hist(), **info)
    rows = {_label: revenue, **(_extra or {})}
    mock.quarterly_financials = pd.DataFrame(
        {pd.Timestamp(k): [rows[r][k] * 1e9 for r in rows] for k in revenue}, index=list(rows))
    with patch("fetch_market.yf.Ticker", return_value=mock):
        if _edgar:
            return fetch_market.fetch_ticker_data("TST", headlines=[], layer_keywords=["x"], layer_tickers=["TST"])
        with patch("edgar.quarterly_revenue", return_value=(None, "off in this test")):
            return fetch_market.fetch_ticker_data("TST", headlines=[], layer_keywords=["x"], layer_tickers=["TST"])


def test_growth_is_date_matched_yoy_not_two_quarters_back():
    # MU's real yfinance revenue on 2026-10-24 ($bn); the latest column is NaN.
    mu = {"2026-08-31": NAN, "2026-05-31": 41.456, "2026-02-28": 23.86,
          "2025-11-30": 13.643, "2025-08-31": 11.315, "2025-05-31": 9.301}
    r = _fetch(mu, earningsGrowth=9.99)
    want = round(41.456 / 9.301 - 1, 4)
    assert r["growth_curr"] is not None and math.isclose(r["growth_curr"], want, abs_tol=1e-4), \
        f"growth_curr {r['growth_curr']}, want true YoY {want} (old code: 2 quarters back = 2.0386)"
    assert r["growth_quarter"] == "2026-05-31", f"growth_quarter {r['growth_quarter']!r}"
    # Feb 2026 has no Feb 2025 quarter here → acceleration unmeasured, not EPS growth.
    assert r["growth_prev"] is None, f"growth_prev {r['growth_prev']}, want None (old code: 1.109 / earningsGrowth)"
    assert "growth_prev" in r["data_missing"], r["data_missing"]
    print(f"PASS: MU growth is date-matched YoY {want:+.1%}; acceleration unmeasured with 5 quarters")


def test_six_quarters_measure_acceleration():
    six = {"2026-06-30": 15.0, "2026-03-31": 13.0, "2025-12-31": 12.0,
           "2025-09-30": 11.0, "2025-06-30": 10.0, "2025-03-31": 10.0}
    r = _fetch(six)
    assert math.isclose(r["growth_curr"], 0.5, abs_tol=1e-4), r["growth_curr"]
    assert math.isclose(r["growth_prev"], 0.3, abs_tol=1e-4), r["growth_prev"]
    print("PASS: 6 quarters give YoY for the latest two quarters (+50%, +30%)")


SIX = {"2026-06-30": 15.0, "2026-03-31": 13.0, "2025-12-31": 12.0,
       "2025-09-30": 11.0, "2025-06-30": 10.0, "2025-03-31": 10.0}


def test_operating_revenue_is_read_when_total_revenue_is_gone():
    """Yahoo stopped filling Total Revenue for every company around
    2026-12-08 (yfinance #3083, #3095) and kept Operating Revenue: 14 runs
    scored all 35 companies with acceleration unmeasured."""
    half = {k: v / 2 for k, v in SIX.items()}
    r = _fetch(SIX, _label="Operating Revenue", _extra={"Gross Profit": half, "Cost Of Revenue": half})
    assert r["growth_curr"] is not None and math.isclose(r["growth_curr"], 0.5, abs_tol=1e-4), r["growth_curr"]
    assert r["growth_prev"] is not None and math.isclose(r["growth_prev"], 0.3, abs_tol=1e-4), r["growth_prev"]
    assert r["growth_quarter"] == "2026-06-30", r["growth_quarter"]
    both = _fetch(SIX, _extra={"Operating Revenue": {k: 1.0 for k in SIX}})   # flat: YoY 0 if read
    assert math.isclose(both["growth_curr"], 0.5, abs_tol=1e-4), "Total Revenue is preferred when both exist"
    print("PASS: Operating Revenue is read when Total Revenue is gone; Total Revenue is still preferred")


def test_operating_revenue_that_is_not_total_revenue_is_replaced():
    """VST's Operating Revenue leaves out hedging revenue (Q3 2026: 5,992 vs
    6,347 filed) and META's its other revenue; for both, Gross Profit + Cost
    Of Revenue is the total filed with the SEC in every quarter. VST's real
    quarters ($bn): the YoY must be the filed +27.7%, not +25.4%."""
    op = {"2026-09-30": 5.992, "2026-06-30": 4.401, "2026-03-31": 5.001, "2025-12-31": 4.957, "2025-09-30": 4.778}
    total = {"2026-09-30": 6.347, "2026-06-30": 4.017, "2026-03-31": 5.640, "2025-12-31": 4.584, "2025-09-30": 4.971}
    gp = {k: v * 0.4 for k, v in total.items()}
    r = _fetch(op, _label="Operating Revenue", _extra={"Gross Profit": gp, "Cost Of Revenue": {k: total[k] - gp[k] for k in total}})
    assert r["growth_curr"] is not None and math.isclose(r["growth_curr"], 0.2768, abs_tol=1e-4), \
        f"growth_curr {r['growth_curr']}, want the filed +27.68%"
    assert r["gm_delta"] == 0.0, f"gross margin must use the same revenue: {r['gm_delta']}"
    print("PASS: an Operating Revenue that isn't Gross Profit + Cost Of Revenue is replaced by that sum (VST +27.7%)")


def test_margin_change_compares_adjacent_quarters_only():
    """Yahoo intermittently leaves out ETN's 2026-06-30 quarter: the old code
    then compared September with March (-0.0089 instead of +0.0124). A missing
    middle quarter leaves gm_delta missing; gross profit is divided by the
    same quarter's revenue (RayDar-DataCenter eb15275, R112)."""
    rev = {"2026-09-30": 8.947, "2026-03-31": 7.451, "2025-12-31": 7.055, "2025-09-30": 6.988}
    gp  = {"2026-09-30": 3.105, "2026-03-31": 2.652, "2025-12-31": 2.598, "2025-09-30": 2.675}
    r = _fetch(rev, _extra={"Gross Profit": gp})
    assert r["gm_delta"] is None and "gm_delta" in r["data_missing"], (r["gm_delta"], r["data_missing"])
    gp = {"2026-06-30": NAN, "2026-03-31": 6.5, "2025-12-31": 4.8, "2025-09-30": 4.4, "2025-06-30": 4.0, "2025-03-31": 4.0}
    r = _fetch(SIX, _extra={"Gross Profit": gp})
    want = round(6.5 / 13.0 - 4.8 / 12.0, 4)
    assert r["gm_delta"] is not None and math.isclose(r["gm_delta"], want, abs_tol=1e-4), (r["gm_delta"], want)
    from score_engine import ScoreEngine
    base = {"growth_curr": 0.5, "growth_prev": 0.3, "gross_margin": 0.4}
    missing = []
    a, _ = ScoreEngine({}).calculate_acceleration({**base, "gm_delta": None}, missing)
    b, _ = ScoreEngine({}).calculate_acceleration({**base, "gm_delta": 0.0}, [])
    assert a == b and "gm_delta" in missing, "a missing margin change adds no bonus and is named"
    print("PASS: the margin change compares adjacent quarters only; otherwise it's missing and named")


def test_radar_reads_the_same_revenue_row():
    import next_nvidia
    mock = _mock_ticker(_hist())
    mock.quarterly_financials = pd.DataFrame({pd.Timestamp(k): [v * 1e9] for k, v in SIX.items()}, index=["Operating Revenue"])
    with patch("next_nvidia.yf.Ticker", return_value=mock), patch("edgar.quarterly_revenue", return_value=(None, "off")):
        r = next_nvidia.fetch_multi_quarter_data("TST")
    assert r["growth_quarters"] == [50.0, 30.0], r["growth_quarters"]
    print("PASS: the radar reads the same revenue row as the dashboard")


def test_growth_history_persists_and_fills_unmeasured_acceleration():
    """Each run stores growth_curr at its quarter-end. Next quarter, that
    stored value is the previous-quarter YoY when EDGAR has none (ASML/TSM),
    and a cross-check when it does. A ticker with no computed YoY stores nothing."""
    import os, json, tempfile
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "growth_history.json")
        run1 = {"compute": [{"ticker": "ASML", "growth_quarter": "2026-06-30", "growth_curr": 0.212,
                             "growth_prev": None, "revenue_source": "yfinance only", "data_missing": ["growth_prev"]},
                            {"ticker": "NONE", "growth_quarter": None, "growth_curr": None, "growth_prev": None}]}
        fetch_market.apply_growth_history(run1, path)
        assert json.load(open(path)) == {"ASML": {"2026-06-30": 0.212}}, open(path).read()
        assert run1["compute"][0]["growth_prev"] is None, "nothing stored yet for the quarter before"
        run2 = {"compute": [{"ticker": "ASML", "growth_quarter": "2026-09-30", "growth_curr": 0.30,
                             "growth_prev": None, "revenue_source": "yfinance only", "data_missing": ["growth_prev"]}]}
        fetch_market.apply_growth_history(run2, path)
        t = run2["compute"][0]
        assert t["growth_prev"] == 0.212 and "growth_prev" not in t["data_missing"], t
        assert "growth_history.json (2026-06-30)" in t["revenue_source"], t["revenue_source"]
        assert json.load(open(path))["ASML"] == {"2026-06-30": 0.212, "2026-09-30": 0.30}
    print("PASS: YoY persisted per quarter-end; next quarter it measures acceleration EDGAR can't")


def test_growth_history_keeps_one_entry_per_quarter_across_source_dates():
    """Yahoo and EDGAR date the same quarter a few days apart (MU: Yahoo
    2026-08-31, EDGAR 2026-09-03). When the label changes between runs, the
    stored quarter must be replaced, not duplicated (found 2026-10-25)."""
    import os, json, tempfile
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "growth_history.json")
        mu = lambda q, g: {"memory": [{"ticker": "MU", "growth_quarter": q, "growth_curr": g, "growth_prev": 3.4572,
                                       "revenue_source": "x", "data_missing": []}]}
        fetch_market.apply_growth_history(mu("2026-09-03", 3.7927), path)   # EDGAR's date (run 1)
        fetch_market.apply_growth_history(mu("2026-08-31", 3.7927), path)   # Yahoo's date (run 2)
        stored = json.load(open(path))["MU"]
        assert list(stored) == ["2026-08-31"], f"same quarter stored twice: {stored}"
    print("PASS: growth_history keeps one entry per quarter when the source date shifts by days")


if __name__ == "__main__":
    import logging
    logging.disable(logging.CRITICAL)
    test_growth_history_keeps_one_entry_per_quarter_across_source_dates()
    test_growth_is_date_matched_yoy_not_two_quarters_back()
    test_six_quarters_measure_acceleration()
    test_operating_revenue_is_read_when_total_revenue_is_gone()
    test_operating_revenue_that_is_not_total_revenue_is_replaced()
    test_margin_change_compares_adjacent_quarters_only()
    test_radar_reads_the_same_revenue_row()
    test_growth_history_persists_and_fills_unmeasured_acceleration()
    print("\nAll revenue-growth tests passed.")
