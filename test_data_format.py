"""
test_data_format.py — a field the pipeline reads that is missing for every
company (or a missing price column) means Yahoo's data format changed: the
run fails instead of scoring without it. Missing for one company is a data
gap and the run goes on. Ported from RayDar-DataCenter (ledger R44).

Root cause this guards against: from 2026-12-08 Yahoo no longer filled Total
Revenue, and 14 runs here succeeded with acceleration unmeasured for all 35
companies, while DataCenter's runs failed on the same data.

No pytest in this environment — plain script. Run: python test_data_format.py
"""

import datetime
from unittest.mock import MagicMock, patch

import pandas as pd

import fetch_market
import main
from test_nan_handling import _mock_ticker

SESSION = datetime.date(2026, 12, 16)
TICKERS = [t for layer in fetch_market.AI_CHAIN_LAYERS.values() for t in layer["tickers"]]
Q = [pd.Timestamp(d) for d in ("2026-09-30", "2026-06-30", "2026-03-31", "2025-12-31", "2025-09-30")]


def _ticker(drop=(), bar_columns=("Close", "Volume")):
    """A company with every expected field, except the rows or info keys in `drop`."""
    bars = pd.DataFrame({c: [100.0 + i for i in range(80)] for c in ("Close", "Volume")},
                        index=pd.bdate_range(end=SESSION, periods=80))
    info = {k: v for k, v in {"marketCap": 1e11, "grossMargins": 0.5, "shortPercentOfFloat": 0.02}.items() if k not in drop}
    m = _mock_ticker(bars, **info)
    for k in drop:
        m.info.pop(k, None)
    m.history.return_value = bars[list(bar_columns)]
    rows = lambda names: pd.DataFrame({q: [10.0] * len([n for n in names if n not in drop]) for q in Q},
                                      index=[n for n in names if n not in drop])
    m.quarterly_financials = rows(["Total Revenue", "Operating Revenue", "Gross Profit"])
    m.quarterly_cashflow = rows(["Capital Expenditure", "Operating Cash Flow"])
    if "ToGrade" in drop:
        m.upgrades_downgrades = pd.DataFrame({"Firm": ["X"]}, index=pd.DatetimeIndex(["2026-12-01"]))
    return m


def _run(make):
    with patch("fetch_market.fetch_all_headlines", return_value=([], set(), [])), \
         patch("fetch_market.apply_growth_history") as stored, \
         patch("edgar.quarterly_revenue", return_value=(None, "off in this test")), \
         patch("fetch_market.yf.Ticker", side_effect=make):
        try:
            return fetch_market.run_pipeline(session=SESSION), stored
        except fetch_market.SchemaError as e:
            return e, stored


def test_a_complete_format_passes():
    out, _ = _run(lambda sym: _ticker())
    assert isinstance(out, dict), out
    assert all("_fields_seen" not in t for ts in out.values() for t in ts), "bookkeeping reached the data"
    print("PASS: with every expected field, the run goes on")


def test_a_field_missing_for_every_company_fails_the_run():
    for drop, named in [(("Total Revenue", "Operating Revenue"), "Operating Revenue"), (("Gross Profit",), "Gross Profit"),
                        (("Capital Expenditure",), "Capital Expenditure"), (("Operating Cash Flow",), "Operating Cash Flow"),
                        (("ToGrade",), "ToGrade"), (("marketCap",), "marketCap"), (("grossMargins",), "grossMargins"),
                        (("shortPercentOfFloat",), "shortPercentOfFloat")]:
        out, stored = _run(lambda sym: _ticker(drop))
        assert isinstance(out, fetch_market.SchemaError), f"{drop}: the run went on"
        assert named in str(out) and f"all {len(TICKERS)} companies" in str(out), str(out)
        assert not stored.called, "growth history was written by a failed run"
    print("PASS: each of the 8 expected fields missing for every company fails the run, by name, before anything is stored")


def test_a_field_missing_for_one_company_is_a_gap():
    out, _ = _run(lambda sym: _ticker(("Total Revenue", "Operating Revenue") if sym == TICKERS[0] else ()))
    assert isinstance(out, dict), out
    one = [t for ts in out.values() for t in ts if t["ticker"] == TICKERS[0]][0]
    assert "growth_prev" in one["data_missing"], one["data_missing"]
    print("PASS: a field missing for one company is a named gap; the run goes on")


def test_a_missing_price_column_fails_the_run():
    out, _ = _run(lambda sym: _ticker(bar_columns=("Close",)))
    assert isinstance(out, fetch_market.SchemaError) and "Volume" in str(out), out
    vix = MagicMock()
    vix.history.return_value = pd.DataFrame({"Price": [17.0] * 45}, index=pd.bdate_range(end=SESSION, periods=45))
    with patch("fetch_market.run_pipeline", return_value={"energy": []}), patch("fetch_market.yf.Ticker", return_value=vix):
        try:
            main.stage_fetch(SESSION)
            raise AssertionError("a macro format change was swallowed as an outage")
        except fetch_market.SchemaError as e:
            assert "Close" in str(e), e
    print("PASS: a missing price column fails the run, for companies and macro alike")


if __name__ == "__main__":
    import logging
    logging.disable(logging.CRITICAL)
    test_a_complete_format_passes()
    test_a_field_missing_for_every_company_fails_the_run()
    test_a_field_missing_for_one_company_is_a_gap()
    test_a_missing_price_column_fails_the_run()
    print("\nAll data-format tests passed.")
