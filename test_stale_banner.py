"""
test_stale_banner.py — the page says so when its data is more than one
trading day older than the last completed US session (Ray, 2026-12-17). The
check runs in the visitor's browser: when runs fail nothing is deployed, so
only the browser knows how old the published page has become. Ported from
RayDar-DataCenter (ledger R112).

Runs the page's own JavaScript in Node under fixed clocks.
No pytest in this environment — plain script. Run: python test_stale_banner.py
"""

import re
import json
import shutil
import datetime
import subprocess

import render
from test_regime_label import _render_page


def _banner_js(page: str) -> str:
    return re.search(r"const DATA_SESSION .*?\nfunction showStaleBanner.*?\n\}\n", page, re.S).group(0)


def _node(js: str):
    assert shutil.which("node"), "node is required for this check and wasn't found"
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8")
    assert out.returncode == 0, out.stderr[-600:]
    return json.loads(out.stdout)


def test_trading_day_rule():
    js = _banner_js(_render_page())
    got = _node(js + """console.log(JSON.stringify([
        lastCompletedSession(new Date("2026-11-26T22:00:00Z")),    // Thanksgiving
        lastCompletedSession(new Date("2026-11-27T20:59:00Z")),    // 15:59 EST
        lastCompletedSession(new Date("2026-11-27T21:01:00Z")),    // 16:01 EST
        lastCompletedSession(new Date("2026-07-06T19:59:00Z")),    // 15:59 EDT, after the Jul 3 holiday
        lastCompletedSession(new Date("2026-07-06T20:01:00Z")),    // 16:01 EDT
        sessionsBehind("2026-11-25", new Date("2026-11-27T22:00:00Z")),
        sessionsBehind("2026-12-04", new Date("2026-12-16T22:00:00Z"))]))""")
    assert got == ["2026-11-25", "2026-11-25", "2026-11-27", "2026-07-02", "2026-07-06", 1, 8], got
    print("PASS: trading days skip weekends and NYSE holidays; a session counts once 16:00 ET passes (EST and EDT)")


def test_shown_only_when_more_than_one_session_behind():
    js = re.sub(r'const DATA_SESSION .*?;', 'const DATA_SESSION = "2026-12-04";', _banner_js(_render_page()), count=1)
    got = _node("const el = {hidden: true, innerHTML: ''}; const document = {getElementById: () => el};\n" + js + """
        const at = t => { el.hidden = true; el.innerHTML = ''; showStaleBanner(new Date(t)); return [el.hidden, el.innerHTML]; };
        console.log(JSON.stringify([at("2026-12-06T12:00:00Z"), at("2026-12-07T22:00:00Z"), at("2026-12-08T20:00:00Z"),
                                    at("2026-12-08T22:00:00Z")]))""")
    assert [g[0] for g in got] == [True, True, True, False], got     # Sunday, 1 behind, 1 behind (before the close), 2 behind
    assert "from the close of Friday, December 4, 2026. 2 newer US trading sessions" in got[3][1], got[3][1]
    print("PASS: hidden over a weekend and one session behind; shown from two, naming the data's date")


def test_page_carries_the_banner_and_its_session():
    page = _render_page()
    assert '<div class="stale-banner" id="stale-banner" role="alert" hidden></div>' in page, "must start hidden"
    assert re.search(r'const DATA_SESSION  = "\d{4}-\d\d-\d\d";', page), "the data's session as an ISO date"
    assert "\nshowStaleBanner();" in page, "never called"
    print("PASS: the page carries the banner (hidden at first) and the data's session")


def test_holiday_list_covers_next_year():
    years = {int(h[:4]) for h in render.NYSE_HOLIDAYS}
    assert render.NYSE_HOLIDAYS_THROUGH >= datetime.date.today().year + 1, "extend NYSE_HOLIDAYS from nyse.com"
    assert years == set(range(min(years), render.NYSE_HOLIDAYS_THROUGH + 1)), sorted(years)
    print(f"PASS: NYSE holidays listed for every year through {render.NYSE_HOLIDAYS_THROUGH}")


if __name__ == "__main__":
    import logging
    logging.disable(logging.CRITICAL)
    test_trading_day_rule()
    test_shown_only_when_more_than_one_session_behind()
    test_page_carries_the_banner_and_its_session()
    test_holiday_list_covers_next_year()
    print("\nAll staleness-banner tests passed.")
