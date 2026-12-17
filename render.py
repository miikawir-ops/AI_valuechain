"""
render.py — HTML dashboard generator and report delivery.
 
Fixes in this version:
  - load_scores_history() handles legacy dict format + corrupt files gracefully
    so scores_history.json is never accidentally wiped on format mismatch
  - _radar_js_data() reads wildcard sparkline directly from full radar list
    (load_cached_radar now returns 'all', not just 'top5') so APP chart renders
  - Ticker names and prices pulled correctly from market_data
  - Data freshness indicator on every card
  - Browser tab timestamp
  - Yesterday comparison (score delta vs previous run)
  - scores_history.json updated after every run
"""
 
import os
import json
import logging
import datetime
import smtplib
from pathlib import Path
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from dotenv import load_dotenv

from score_engine import METHOD_VERSION
 
load_dotenv()
log = logging.getLogger(__name__)
 
DELIVERY_METHOD  = os.getenv("DELIVERY_METHOD", "console")
EMAIL_SENDER     = os.getenv("EMAIL_SENDER", "")
EMAIL_PASSWORD   = os.getenv("EMAIL_PASSWORD", "")
EMAIL_RECIPIENT  = os.getenv("EMAIL_RECIPIENT", "")
SMTP_HOST        = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT        = int(os.getenv("SMTP_PORT", 587))
TELEGRAM_TOKEN   = os.getenv("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
 
SCORES_HISTORY_FILE = "scores_history.json"
# Link previews (LinkedIn, Slack, X) and the footer author line (Ray,
# 2026-10-30). Static text only: a preview is cached, so no live figures.
SITE_URL         = "https://raydar.fi/"
SITE_TITLE       = "RayDar — AI value chain intelligence"
SITE_DESCRIPTION = ("RayDar tracks the AI value chain, from power and chips to cloud and software, and flags "
                    "where revenue acceleration meets supply constraints. Updated on weekdays. Not financial advice.")
OG_IMAGE_ALT     = "RayDar — AI value chain intelligence. Dark radar-style title card."
AUTHOR_LINKEDIN_URL = "https://www.linkedin.com/in/miika-wires-84055a44/"   # the footer links "LinkedIn" to it
# Sessions kept in scores_history.json: enough for the heat trail's 90 calendar
# days (about 64 sessions), as in RayDar-DataCenter.
MAX_HISTORY_DAYS    = 70
# Dated note on the sessions scored without company revenue (Ray, 2026-12-17;
# scores_detail_errata.json). Shown until the last of them has left the heat
# trail's HEAT_TRAIL_DAYS calendar days.
HEAT_TRAIL_DAYS     = 90
ERRATA_NOTE_LAST    = "2026-12-15"
ERRATA_NOTE         = ("a data source change meant company revenue wasn't measured, so the scores, ratings and signals "
                       "published for these sessions were wrong. They're excluded from the history. December 16 was "
                       "corrected the next day.")
# NYSE full-day holidays, as published at nyse.com/markets/hours-calendars
# (2026-2028, copied from RayDar-DataCenter, read there 2026-12-17). The
# staleness banner counts trading days with them. Early closes (13:00 ET)
# aren't listed: the banner then treats the day as closing at 16:00, which
# only delays it. Extend the list when NYSE publishes 2029;
# test_stale_banner.py fails once it no longer covers the next calendar year.
NYSE_HOLIDAYS = (
    "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25",
    "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
    "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
    "2028-01-17", "2028-02-21", "2028-04-14", "2028-05-29", "2028-06-19",
    "2028-07-04", "2028-09-04", "2028-11-23", "2028-12-25",
)
NYSE_HOLIDAYS_THROUGH = 2028
EARNINGS_BADGE_DAYS = 14   # card shows a ticker's earnings date only this close to the session
UNMEASURED_NOTE_SHARE = 0.25   # layer card names unmeasured acceleration above this market-cap share
RADAR_HIGH_GROWTH_PCT = 25     # radar names unmeasured companies with YoY at or above this

# score_engine.METHOD_VERSION: the first history entry under a new version is
# flagged methodology_change (for backtests). The page compares nothing across
# versions, marks the last old-method day in the heat trail, and shows
# METHOD_NOTE, dated, for METHOD_NOTE_DAYS calendar days after it.
METHOD_NOTE      = ("Revenue growth is now true year-over-year (each quarter vs the same quarter a year "
                    "earlier), with SEC filings filling quarters Yahoo Finance lacks. HBM memory's earlier "
                    "Red rested on a 2-quarter calculation; colour changes since then reflect the fix, "
                    "not a market move.")
METHOD_NOTE_DAYS = 7
 
CC = {
    "Red":    {"bg":"#FCEBEB","border":"#E24B4A","pill":"#E24B4A","pft":"#FCEBEB","lbl":"Hot",      "tc":"#791F1F"},
    "Orange": {"bg":"#FAEEDA","border":"#EF9F27","pill":"#EF9F27","pft":"#FAEEDA","lbl":"Emerging",  "tc":"#633806"},
    "Green":  {"bg":"#EAF3DE","border":"#639922","pill":"#639922","pft":"#EAF3DE","lbl":"Neutral",   "tc":"#27500A"},
    "Blue":   {"bg":"#E6F1FB","border":"#378ADD","pill":"#378ADD","pft":"#E6F1FB","lbl":"Cooling",   "tc":"#0C447C"},
}
 
def company_rating(score: float, delta: float, color: str, is_hype: bool) -> str:
    """A/B/C/D rating for individual companies."""
    if color in ("Red", "Orange") and delta > 20 and not is_hype:
        return "A"
    elif color in ("Red", "Orange", "Green") and delta > 0 and not is_hype:
        return "B"
    elif is_hype or delta < -5:   # decelerating: score_engine.DECEL_THRESHOLD in pp
        return "C"
    else:
        return "B"
 
 
def rating_forecast(current_rating: str, delta: float, delta_band: str,
                    is_hype: bool, color: str) -> dict:
    """Forecast where rating is heading based on momentum signals."""
    if delta_band == "unmeasured":
        return {"direction": "→", "target": current_rating, "label": "Acceleration not measured",
                "color": "#888780", "reason": "Fewer than 6 quarters of revenue data — no trend to judge"}
    accelerating   = delta_band == "accelerating"
    decelerating   = delta_band == "decelerating"
    hot_layer      = color in ("Red", "Orange")
    real_hype_risk = is_hype and delta < 0
 
    if current_rating == "A":
        if decelerating and real_hype_risk:
            return {"direction": "↓", "target": "C", "label": "Warning — hype peaking",
                    "color": "#E24B4A", "reason": "Growth decelerating with hype risk"}
        elif decelerating:
            return {"direction": "↓", "target": "B", "label": "Watch for pullback",
                    "color": "#EF9F27", "reason": "Growth decelerating from peak"}
        else:
            return {"direction": "→", "target": "A", "label": "Holding strong",
                    "color": "#27500A", "reason": "Sustained acceleration"}
    elif current_rating == "B":
        if accelerating and hot_layer:
            return {"direction": "↑", "target": "A", "label": "Accelerating as an Orange/Red company",
                    "color": "#27500A", "reason": "Accelerating more than 5 pp, and the company itself is Orange or Red"}
        elif real_hype_risk or (decelerating and delta < -10):
            return {"direction": "↓", "target": "C", "label": "Downgrade risk",
                    "color": "#E24B4A", "reason": "Growth slowing with hype or sharp delta drop"}
        elif decelerating:
            return {"direction": "↓", "target": "C", "label": "Watch closely",
                    "color": "#EF9F27", "reason": "Growth decelerating — monitor next quarter"}
        else:
            # Fallback: meets no upgrade or downgrade condition — neutral wording,
            # since the company can still be accelerating (AMAT +13.4 pp, Green).
            return {"direction": "→", "target": "B", "label": "No rating change signalled",
                    "color": "#378ADD", "reason": "Meets no upgrade or downgrade condition"}
    elif current_rating == "C":
        if accelerating and not real_hype_risk:
            return {"direction": "↑", "target": "B", "label": "Accelerating from C",
                    "color": "#EF9F27", "reason": "YoY up more than 5 pp from a C rating"}
        elif real_hype_risk and decelerating:
            # No D rating exists (company_rating returns A, B or C), so nothing
            # forecasts one (Ray, 2026-10-24).
            return {"direction": "→", "target": "C", "label": "Deteriorating",
                    "color": "#E24B4A", "reason": "Hype flag with YoY down more than 5 pp"}
        else:
            return {"direction": "→", "target": "C", "label": "Still cautious",
                    "color": "#EF9F27", "reason": "No clear recovery signal yet"}
    # A, B and C are the only ratings company_rating returns.
 
 
# Companies whose reported operating revenue includes unrealized hedge
# marks, verified in their 10-Q notes (Ray, 2026-11-17). Display-only: a chip
# on the card, never a score, colour or rating input. ticker -> source note.
HEDGE_MARK_REVENUE = {
    "VST": "Vistra Q3 2026 10-Q: commodity derivative gains and losses are reported in operating revenues "
           "(unrealized: +$519m in Q3 2026, −$562m in Q2 2026)",
    "CEG": "Constellation Q3 2026 10-Q: operating revenues include unrealized losses of $362m (Q3 2026) "
           "and $320m (Q2 2026)",
}

LAYER_NAMES = {
    "energy":   ("Energy",      "power infra"),
    "compute":  ("Semicon",     "& chip design"),
    "memory":   ("HBM memory",  "storage"),
    "infra":    ("Data center", "& bandwidth"),
    "cloud":    ("Cloud",       "hyperscalers"),
    "software": ("AI software", "& observability"),
    "security": ("AI security", "& governance"),
}

# Sub-agent deep-dive links — layer_id -> {"url", "label"}. Absent layer_id
# = no affordance rendered. Label travels with the URL so a new sub-agent
# needs only a new entry here, no buildChain() template edit, to get its
# own named affordance ("Enter <product name> ↗") on its layer card.
LAYER_DEEP_DIVE_URLS = {
    "infra": {"url": "https://datacenter.raydar.fi/",
              "label": "Enter RayDar Data Center"},
}
 
DAYS = ["Mon","Tue","Wed","Thu","Fri","Sat","Sun"]
 
 
# ── History helpers ───────────────────────────────────────────────────────────
 
def load_scores_history() -> list:
    """Load scores history from disk.
 
    Handles three cases gracefully:
      1. File does not exist yet               → return []
      2. Current format: list of daily entries → return as-is
      3. Legacy format: dict keyed by date     → convert to sorted list
      4. Corrupt / unreadable file             → log warning, return []
 
    This prevents scores_history.json from being silently wiped when the file
    exists but is in an unexpected format (e.g. after a git reset).
    """
    p = Path(SCORES_HISTORY_FILE)
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text())
 
        if isinstance(data, list):
            return data                          # ✅ expected format
 
        if isinstance(data, dict):
            # Legacy format — convert so appending continues to work
            log.warning(
                "scores_history.json is in legacy dict format — converting to list. "
                "History will be preserved."
            )
            converted = [
                {"date": date_key, "scores": scores}
                for date_key, scores in data.items()
            ]
            return sorted(converted, key=lambda x: x.get("date", ""))
 
        log.warning(f"scores_history.json unexpected type {type(data)} — starting fresh")
        return []
 
    except Exception as e:
        log.warning(f"scores_history.json unreadable ({e}) — starting fresh")
        return []
 
 
def valid_scores_history() -> list:
    """The stored history without sessions whose runs are all errata: what
    the page compares with and draws. save_scores_history works on the full
    list, so those entries stay in the file."""
    import errata
    excluded = errata.missing_sessions()
    return [e for e in load_scores_history() if e.get("date") not in excluded]


def _date_key(session_date) -> str:
    """Format a date-like value as the "YYYY-MM-DD" key used throughout
    scores_history.json, keyed by trading session — not the UTC run date."""
    return session_date.strftime("%Y-%m-%d") if hasattr(session_date, "strftime") else str(session_date)


def save_scores_history(scored_data: dict, session_date, action_ticker: str = "", action_price: float = None):
    # An empty result is never saved: it would replace the session's stored
    # entry with no layers, and confirmation would then read it as missing.
    if not scored_data:
        raise ValueError(f"Empty scoring result for {_date_key(session_date)}: not saved over the stored history")
    history = load_scores_history()
    session_key = _date_key(session_date)
    # An entry stored under another method is kept as published: it's what
    # the site showed for that session. This method's first entry is written
    # when the data date advances (e.g. a Saturday run of Friday's close
    # leaves Friday's old-method record alone).
    existing = next((e for e in history if e.get("date") == session_key), None)
    if existing and existing.get("method") != METHOD_VERSION:
        log.info(f"  {session_key} is stored under method {existing.get('method') or 'pre-2026-10'}; "
                 f"kept as published, not overwritten")
        return
    # Same method: the last run per session overwrites, so a run just after
    # midnight UTC updates the prior session's entry instead of creating a
    # spurious new-day column.
    history = [e for e in history if e.get("date") != session_key]
    earlier = [e for e in history if e.get("date", "") < session_key]
    changed = bool(earlier) and earlier[-1].get("method") != METHOD_VERSION
    history.append({
        "date":          session_key,
        "method":        METHOD_VERSION,
        **({"methodology_change": True, "methodology_note": METHOD_NOTE} if changed else {}),
        "time":          datetime.datetime.now().strftime("%H:%M"),
        "action_ticker": action_ticker,
        "action_price":  action_price,
        "scores": {
            layer_id: {
                "score": result["best"].get("score", 0),
                "color": result["best"].get("color", "Green"),
                "ratings": {
                    t.get("ticker"): company_rating(
                        t.get("score", 0),
                        (t.get("fund_delta") or 0) * 100,
                        t.get("color", "Green"),
                        t.get("is_hype", False)
                    )
                    for t in result.get("all_tickers", [])
                    if t.get("ticker")
                }
            }
            for layer_id, result in scored_data.items()
            if "best" in result
        }
    })
    history = history[-MAX_HISTORY_DAYS:]
    Path(SCORES_HISTORY_FILE).write_text(json.dumps(history, indent=2))
    log.info(f"  Scores history saved ({len(history)} days)")
 
 
def get_yesterday_scores(scored_data: dict, session_date) -> tuple:
    """Returns (date, {layer_id: {score, color}}) for the most recent session
    stored before this one, or (None, {}). The card labels the score delta
    with that date — the session being compared against, not the current
    one (ported from RayDar-DataCenter, ledger R42). Errata sessions are
    skipped: the last valid session is the baseline."""
    history = valid_scores_history()
    session_key = _date_key(session_date)
    prev = [e for e in history if e.get("date") and e["date"] < session_key]
    if not prev:
        return None, {}
    return prev[-1]["date"], prev[-1].get("scores", {})
 
 
# ── Ticker lookup ─────────────────────────────────────────────────────────────
 
def build_ticker_lookup(market_data: dict) -> dict:
    lookup = {}
    for tickers in market_data.values():
        for t in (tickers or []):
            if t and t.get("ticker"):
                lookup[t["ticker"]] = t
    return lookup
 
 
# ── HTML sections ─────────────────────────────────────────────────────────────
 
def _upcoming_earnings(layer_tickers: list, session_date) -> list:
    """The layer's real next-earnings dates (fetch_market's next_earnings,
    from yfinance .calendar) falling 0-EARNINGS_BADGE_DAYS days after the
    session, soonest first. A ticker with no date (failed fetch) is left out."""
    session = session_date.date() if isinstance(session_date, datetime.datetime) else session_date
    out = []
    for t in (layer_tickers or []):
        try:
            d = datetime.date.fromisoformat(t.get("next_earnings") or "")
        except (AttributeError, ValueError):
            continue
        if 0 <= (d - session).days <= EARNINGS_BADGE_DAYS:
            out.append((d, t["ticker"]))
    return [{"sym": sym, "date": f"{d:%b} {d.day}"} for d, sym in sorted(out)]


def _quarter_label(iso: str | None) -> str | None:
    """"2026-09-03" → "Sep 3, 2026"; None or unparseable → None."""
    try:
        d = datetime.date.fromisoformat(iso)
    except (TypeError, ValueError):
        return None
    return f"{d:%b} {d.day}, {d.year}"


def _unmeasured_acceleration(all_scores: list) -> dict | None:
    """Companies whose revenue acceleration isn't measured (fund_delta None)
    and their share of the layer's market cap — for the layer card when the
    share is material (> UNMEASURED_NOTE_SHARE), e.g. ASML + TSM in compute."""
    total = sum(t.get("market_cap") or 0 for t in all_scores)
    gaps  = [t for t in all_scores if t.get("fund_delta") is None]
    if not gaps or not total:
        return None
    share = sum(t.get("market_cap") or 0 for t in gaps) / total
    if share <= UNMEASURED_NOTE_SHARE:
        return None
    return {"syms": [t.get("ticker", "?") for t in gaps], "share": round(share, 3)}


def _chain_js_data(scored_data: dict, market_data: dict, yesterday: dict, session_date) -> str:
    """Build the LAYERS JS array with real data from market_data."""
    ticker_lookup = build_ticker_lookup(market_data)
    # Build yesterday rating lookup: {ticker: rating}
    yesterday_ratings = {}
    for layer_scores in yesterday.values():
        for ticker, rating in layer_scores.get("ratings", {}).items():
            yesterday_ratings[ticker] = rating
    layers = []
 
    for layer_id, layer_result in scored_data.items():
        best       = layer_result.get("best", {})
        color      = best.get("color", "Green")
        score      = round(best.get("score", 0), 1)
        all_scores = layer_result.get("all_tickers", [])
 
        # Yesterday comparison
        prev       = yesterday.get(layer_id, {})
        prev_score = prev.get("score")
        prev_color = prev.get("color", "")
        if prev_score is not None:
            delta_score   = round(score - prev_score, 1)
            color_changed = color != prev_color
        else:
            delta_score   = None
            color_changed = False
 
        # News velocity — the layer's own best (highest-scoring) ticker's news, not a scan/fallback
        news_vel = best.get("news_velocity")   # None: its feed failed (missing, not 0)
 
        fund_delta = best.get("fund_delta")   # None = acceleration not measured
 
        # Build ticker list
        tickers_out = []
        for t_scored in all_scores[:4]:
            sym       = t_scored.get("ticker", "")
            raw       = ticker_lookup.get(sym, {})
            raw_delta = (t_scored.get("fund_delta") or 0) * 100
            if t_scored.get("fund_delta") is None:
                delta_band = "unmeasured"   # fewer than 6 quarters: no trend, not "stable"
            else:
                delta_band = "accelerating" if raw_delta > 5 else "decelerating" if raw_delta < -5 else "stable"
            hist_raw  = raw.get("price_history", [])
            sparkline = [round(p, 2) for p in hist_raw[-30:]] if hist_raw else []
            t_color      = t_scored.get("color", "Green")
            t_hype       = t_scored.get("is_hype", False)
            t_delta      = (t_scored.get("fund_delta") or 0) * 100
            t_rating     = company_rating(t_scored.get("score", 0), t_delta, t_color, t_hype)
            t_prev_rating = yesterday_ratings.get(sym, "")
            rating_changed = t_prev_rating and t_prev_rating != t_rating
            r30 = t_scored.get("price_30d_return")
            if r30 is None:
                r30 = raw.get("price_30d_return")
            tickers_out.append({
                "sym":        sym or "?",
                "name":       t_scored.get("name") or raw.get("name") or sym or "?",
                "price":      raw.get("price"),
                "ret30":      round(r30 * 100, 1) if r30 is not None else None,   # missing → "—", not 0%
                "delta_band": delta_band,
                "accel_pp":   round(raw_delta, 1) if t_scored.get("fund_delta") is not None else None,
                "gross_margin_pct": round(raw["gross_margin"] * 100, 1) if raw.get("gross_margin") is not None else None,
                "price_div":  t_scored.get("divergence") if (t_scored.get("divergence") or {}).get("flag") else None,
                "hype":       t_hype,
                "hedge_marks": HEDGE_MARK_REVENUE.get(sym),
                "color":      t_color,
                "sparkline":  sparkline,
                "rating":       t_rating,
                "prev_rating":  t_prev_rating,
                "rating_up":    rating_changed and ord(t_rating) < ord(t_prev_rating),
                "rating_down":  rating_changed and ord(t_rating) > ord(t_prev_rating),
                "forecast":     rating_forecast(t_rating, t_delta, delta_band, t_hype, t_color),
                "run_rate":     round(raw.get("revenue_quarterly", 0) * 4 / 1e9, 1) if (raw.get("revenue_quarterly") or 0) > 0 else None,
                "pct_of_high":  round((raw["price"] / raw["week52_high"]) * 100) if raw.get("week52_high") and raw.get("price") is not None else None,
                "week52_high":  raw.get("week52_high"),
                "week52_low":   raw.get("week52_low"),
                # Revenue YoY and the quarter-end it describes (EDGAR can supply a
                # newer quarter than yfinance; the card must say which).
                "growth_yoy":   round(raw["growth_curr"] * 100, 1) if raw.get("growth_curr") is not None else None,
                "growth_q":     _quarter_label(raw.get("growth_quarter")),
            })
 
        n1, n2 = LAYER_NAMES.get(layer_id, (layer_id.upper(), ""))
        if fund_delta is None:
            momentum_label = "not measured"
        else:
            momentum_band  = "strong" if abs(fund_delta*100) > 20 else "moderate" if abs(fund_delta*100) > 5 else "mild"
            momentum_label = ("+" if fund_delta >= 0 else "-") + momentum_band
 
        # Narrative vs fundamental divergence detection
        divergence     = False
        divergence_msg = ""
        # Not evaluated without measured acceleration — no stand-in 0.
        if fund_delta is None or news_vel is None:
            pass
        elif news_vel >= 4 and fund_delta < -0.05:
            divergence     = True
            divergence_msg = (
                "News narrative is active but revenue growth is decelerating. "
                "The market story is running ahead of reported financials. "
                "This layer may be driven by sentiment rather than fundamental acceleration."
            )
        elif news_vel >= 5 and fund_delta < 0.03 and color == "Green":
            divergence     = True
            divergence_msg = (
                "News activity detected but fundamental acceleration is weak. "
                "The investment narrative exists but has not yet shown up in quarterly earnings. "
                "Watch for confirmation in next results before positioning."
            )
 
        layers.append({
            "id":             layer_id,
            "n1":             n1,
            "n2":             n2,
            "score":          score,
            "color":          color,
            "news_vel":       int(news_vel) if news_vel is not None else None,
            "momentum_label": momentum_label,
            "delta_score":    delta_score,
            "prev_color":     prev_color,
            "color_changed":  color_changed,
            "tickers":        tickers_out,
            "divergence":     divergence,
            "divergence_msg": divergence_msg,
            "deep_dive":      LAYER_DEEP_DIVE_URLS.get(layer_id),
            "earnings":       _upcoming_earnings(market_data.get(layer_id), session_date),
            "unmeasured":     _unmeasured_acceleration(all_scores),
            "floor":          layer_result.get("leader_floor"),
            "price_div":      [t.get("ticker") for t in all_scores if (t.get("divergence") or {}).get("flag")],
        })
 
    return json.dumps(layers)
 
 
def _analysis_sections(analysis: str):
    """Parse analysis markdown into clean section dicts."""
    sections      = []
    current_title = ""
    current_lines = []
 
    for line in analysis.split("\n"):
        line = line.strip()
        is_header   = False
        header_text = ""
        if line.startswith("### "):
            header_text = line[4:].strip(); is_header = True
        elif line.startswith("## "):
            header_text = line[3:].strip(); is_header = True
        elif line.startswith("**##") or line.startswith("**###"):
            header_text = line.replace("**##","").replace("**###","").replace("**","").strip()
            is_header = True
 
        if is_header:
            if current_title:
                body = " ".join(current_lines).strip()
                if body:
                    sections.append((current_title, body))
            current_title = header_text
            current_lines = []
        elif line:
            cleaned = (line
                .replace("**","").replace("```","").replace("`","").replace("---","").strip())
            if cleaned:
                current_lines.append(cleaned)
 
    if current_title and current_lines:
        sections.append((current_title, " ".join(current_lines).strip()))
 
    if not sections and analysis.strip():
        sections = [("Daily Analysis", analysis.strip())]
 
    main   = sections
    action = None
    for i, (title, body) in enumerate(sections):
        if any(kw in title.upper() for kw in ["ONE ACTION", "ACTION", "💡"]):
            action = (title, body)
            main   = sections[:i] + sections[i+1:]
            break
 
    if not action and len(sections) > 1:
        action = sections[-1]
        main   = sections[:-1]
 
    main_js   = json.dumps([{"title": t, "body": b} for t, b in main])
    action_js = json.dumps({"title": action[0], "body": action[1]}) if action else "null"
    return main_js, action_js
 
 
# ── JS data builders ──────────────────────────────────────────────────────────
 
def _history_js_data(history: list, scored_data: dict) -> str:
    import errata
    excluded  = errata.missing_sessions()
    layer_ids = list(scored_data.keys())
    date_map  = {e["date"]: e.get("scores", {}) for e in history}
    old_dates = [e["date"] for e in history if e.get("date") and e.get("method") != METHOD_VERSION]
    boundary  = max(old_dates) if old_dates else None   # last session under an older method
    today     = datetime.datetime.now().date()
    days_out  = []
    for i in range(HEAT_TRAIL_DAYS - 1, -1, -1):
        d     = today - datetime.timedelta(days=i)
        d_str = d.strftime("%Y-%m-%d")
        day_data = {
            "date":  d_str,
            "label": d.strftime("%b %d"),
            "short": d.strftime("%d"),
            "layers": {},
            "method_boundary": d_str == boundary,
            "excluded": excluded.get(d_str),   # errata session: a gap, with the reason
        }
        scores = date_map.get(d_str, {})
        for lid in layer_ids:
            day_data["layers"][lid] = scores[lid].get("color","none") if lid in scores else "none"
        days_out.append(day_data)
    return json.dumps({"layer_ids": layer_ids, "days": days_out})
 
 
def _radar_js_data(radar_data: list) -> str:
    """Build JS-safe radar data.
 
    radar_data is now the FULL ranked list from load_cached_radar() (which
    returns 'all', not just 'top5').  This means wildcard candidates sitting
    outside the top 5 (e.g. APP) are present and carry their sparkline.
    """
    MAIN_25 = {
        "CEG","VST","PWR","GEV","ETN",
        "NVDA","AMD","AVGO","ASML","TSM","ARM","CDNS",
        "MU","WDC","AMAT","LRCX",
        "VRT","ANET","EQIX","SMCI","CSCO","CIEN",
        "MSFT","GOOGL","AMZN","META",
        "PLTR","NOW","SNOW","CRM","DDOG",
        "CRWD","PANW","S","OKTA",
    }
 
    # ── Wildcard: lowest analyst coverage outside MAIN_25 ────────────────────
    wildcard     = None
    wc_candidates = [
        r for r in radar_data
        if r.get("ticker") not in MAIN_25
        and (r.get("accel", {}).get("latest_growth") or 0) >= 10
        and (r.get("gross_margin") or 0) > 0
    ]
    if wc_candidates:
        wc_candidates.sort(key=lambda x: (x.get("analyst_count", 99), -(x.get("score") or 0)))   # unmeasured: score None
        wc    = wc_candidates[0]
        accel = wc.get("accel", {})
        wc_traj = []
        for g in wc.get("growth_quarters", [])[:4]:
            wc_traj.append("🔥" if g and g > 50 else "↑" if g and g > 20 else "→" if g and g > 0 else "↓")
 
        # sparkline comes directly from next_nvidia.py via the full ranked list
        wc_spark = [round(float(p), 2) for p in wc.get("sparkline", [])][-30:]
 
        wildcard = {
            "ticker":        wc.get("ticker", "?"),
            "name":          wc.get("name", "?"),
            "layer":         wc.get("layer", "?"),
            "score":         wc.get("score", 0),
            "ret_1mo":       wc.get("ret_1mo", 0),
            "ret_3mo":       wc.get("ret_3mo", 0),
            "gross_margin":  wc.get("gross_margin"),
            "analyst_count": wc.get("analyst_count", 0),
            "confidence":    accel.get("confidence", "LOW"),
            "consecutive":   accel.get("consecutive_accel", 0),
            "latest_growth": accel.get("latest_growth"),
            "trajectory":    wc_traj,
            "sparkline":     wc_spark,   # ← populated from full list
        }
 
    # ── Top 5 cards ───────────────────────────────────────────────────────────
    out = []
    # Top 5: measured acceleration only (Ray, 2026-10-24). next_nvidia puts
    # the measured, ranked companies first; the unmeasured follow, marked.
    measured = [r for r in radar_data if (r.get("accel") or {}).get("measured")]
    for r in measured[:5]:
        accel    = r.get("accel", {})
        quarters = r.get("growth_quarters", [])
        traj = []
        for g in quarters[:4]:
            if g is None:        traj.append("?")
            elif g > 50:         traj.append("🔥")
            elif g > 20:         traj.append("↑")
            elif g > 0:          traj.append("→")
            else:                traj.append("↓")
 
        out.append({
            "ticker":        r.get("ticker", "?"),
            "name":          r.get("name", "?"),
            "layer":         r.get("layer", "?"),
            "score":         r.get("score", 0),
            "ret_1mo":       r.get("ret_1mo"),
            "ret_3mo":       r.get("ret_3mo"),
            "gross_margin":  r.get("gross_margin"),
            "analyst_count": r.get("analyst_count", 0),
            "consecutive":   accel.get("consecutive_accel"),
            "compared":      accel.get("compared"),
            "trend_delta":   accel.get("trend_delta"),
            "latest_growth": accel.get("latest_growth"),
            "quarter":       _quarter_label(r.get("growth_quarter")),
            "trajectory":    traj,
        })
 
    # High growers whose acceleration can't be measured yet (fewer than 6
    # quarters, e.g. young IPOs): named, not silently dropped.
    unmeasured = [{"ticker": r.get("ticker"), "latest_growth": (r.get("accel") or {}).get("latest_growth")}
                  for r in radar_data if not (r.get("accel") or {}).get("measured")
                  and ((r.get("accel") or {}).get("latest_growth") or 0) >= RADAR_HIGH_GROWTH_PCT]
    return json.dumps({"top5": out, "wildcard": wildcard, "unmeasured": unmeasured})
 
 
# ── Master HTML builder ───────────────────────────────────────────────────────

# Hyperscaler capex card (capex.py; Ray, 2026-11-01), above the signal
# scores in DataCenter's dark strip style. Display-only: it reads the run's
# layer scores for the supply side and feeds nothing back.
CAPEX_SUPPLY_LAYERS = ["energy", "compute", "memory", "infra"]   # capex recipients; Cloud is the spender
CAPEX_FLOWS = [("Accelerators and servers", "Semicon, HBM memory"),
               ("Networking, cooling, racks", "Data center"),
               ("Buildings and power", "Data center, Energy")]
DATACENTER_URL = "https://datacenter.raydar.fi/"
# Text colours on the dark strip (contrast checked against its background).
CX_DIR_COLOR   = {"accelerating": "#97C459", "stable": "#FAC775", "decelerating": "#F09595"}
CX_LAYER_COLOR = {"Red": "#F09595", "Orange": "#FAC775", "Green": "#97C459", "Blue": "#85B7EB"}


def _qdate(iso: str) -> str:
    d = datetime.date.fromisoformat(iso)
    return f"{d:%b} {d.day}, {d.year}"


def _bn(v: float, sign: bool = False) -> str:
    return f"{'−' if v < 0 else ('+' if sign else '')}${abs(v) / 1e9:.1f}bn"


def _funding_html(f: dict | None) -> str:
    """The funding lines: facts only, no forecast (Ray, 2026-11-02)."""
    f = f or {}
    if not f.get("available"):
        return f'<div class="cx-fund">Funding: not available this run ({f.get("note", "no data")})</div>'
    if f.get("capex_to_ocf") is None:
        line = f'Funding: operating cash flow was not positive this quarter; free cash flow {_bn(f["fcf"], True)}.'
    else:
        line = (f'Funding: capex was {f["capex_to_ocf"] * 100:.0f}% of operating cash flow this quarter '
                f'({_bn(f["capex"])} vs {_bn(f["ocf"])}); free cash flow {_bn(f["fcf"], True)}.')
        if f["capex_to_ocf"] > 1:
            line += (" The difference came from other sources such as cash on hand or financing; "
                     "this card doesn't show which.")
    if f.get("ttm_available") and f.get("ttm_capex_to_ocf") is not None:
        ttm = f"Last four quarters: capex {f['ttm_capex_to_ocf'] * 100:.0f}% of operating cash flow."
    else:
        ttm = f"Last four quarters: not available ({f.get('ttm_note', 'no data')})."
    return f'<div class="cx-fund">{line}</div><div class="cx-fund">{ttm}</div>'


def _qlabel(iso: str) -> str:
    d = datetime.date.fromisoformat(iso)
    return f"Q{(d.month - 1) // 3 + 1}'{d:%y}"


def _capex_html(cx: dict | None, scored_data: dict) -> str:
    """The capex strip above the signal scores: the direction as the
    headline, the dollar line, a four-quarter YoY chart, the supply side,
    the companies, the beneficiary chips, one caveat line and the rest
    behind Details. Missing data is said, never shown as zero."""
    import html as _h
    cx = cx or {"available": False, "reason": "not fetched this run", "companies": []}
    chart = ""
    if cx.get("available"):
        d = cx.get("direction")
        col = CX_DIR_COLOR.get(d, "#C8D4E8")
        arrow = {"accelerating": "▲", "decelerating": "▼", "stable": "—"}.get(d, "")
        n = len(cx["companies"])
        part = "" if cx["included"] == n else f" · {cx['included']} of {n} companies"
        if d:
            head = (f'<div class="capex-dir" style="color:{col}">{arrow} {d.capitalize()}'
                    f'<span class="cx-pp">{cx["change_pp"]:+.1f} pp vs the previous quarter · '
                    f'{cx.get("accelerating_companies", 0)} of {sum(1 for c in cx["companies"] if c.get("trend"))} '
                    f'companies accelerating</span></div>')
        else:
            head = (f'<div class="capex-dir" style="color:#C8D4E8">Direction not measured'
                    f'<span class="cx-pp">{_h.escape(cx.get("direction_note", ""))}</span></div>')
        head += (f'<div class="capex-meta">${cx["total"] / 1e9:.1f}bn in the quarter ending {_qdate(cx["quarter"])} '
                 f'· {cx["yoy"] * 100:+.1f}% vs a year earlier{part}</div>')
        head += _funding_html(cx.get("funding"))
        hist = cx.get("history") or []
        if hist:
            top = max(abs(h["yoy"]) for h in hist) or 1
            bars = "".join(
                f'<div class="cx-col"><span class="cx-val">{h["yoy"] * 100:+.1f}%</span>'
                f'<div class="cx-bar{" cx-last" if i == len(hist) - 1 else ""}{" cx-neg" if h["yoy"] < 0 else ""}" '
                f'style="height:{max(4, round(56 * abs(h["yoy"]) / top))}px"></div>'
                f'<span class="cx-q">{_qlabel(h["quarter"])}</span></div>' for i, h in enumerate(hist))
            label = ", ".join(f"{_qlabel(h['quarter'])} {h['yoy'] * 100:+.1f}%" for h in hist)
            chart = (f'<div class="cx-chart" role="img" aria-label="Aggregate capex, YoY by quarter: {label}">'
                     f'<div class="cx-chart-lbl">Aggregate YoY by quarter</div><div class="cx-bars">{bars}</div></div>')
    else:
        head = (f'<div class="capex-dir" style="color:#C8D4E8">— Not available this run</div>'
                f'<div class="capex-meta">{_h.escape(cx.get("reason", ""))}</div>')
    supply = [(lid, scored_data[lid]["best"]) for lid in CAPEX_SUPPLY_LAYERS if lid in scored_data]
    if supply:
        lid, b = max(supply, key=lambda x: x[1]["score"])
        sup = (f'<div class="cx-supply">Supply side: <b style="color:{CX_LAYER_COLOR.get(b["color"], "#fff")}">'
               f'{LAYER_NAMES[lid][0]}</b> · {b["score"]:.0f} · {b["color"]}'
               f'<span class="cx-sub"> (highest-scoring capex recipient)</span></div>')
    else:
        sup = '<div class="cx-supply">Supply side: no layer scores this run</div>'
    cos = []
    for c in cx.get("companies", []):
        if c.get("status") == "included":
            tr = c.get("trend")
            trend = (f' <span style="color:{CX_DIR_COLOR[tr]}">{ {"accelerating": "▲", "decelerating": "▼"}.get(tr, "—") } '
                     f'{c["change_pp"]:+.1f} pp</span>') if tr else ""
            ratio = f' · capex {c["capex_to_ocf"] * 100:.0f}% of OCF' if c.get("capex_to_ocf") is not None else ""
            cos.append(f'<span class="capex-co"><b>{c["ticker"]}</b> {_qdate(c["quarter"])} · '
                       f'${c["value"] / 1e9:.1f}bn · {c["yoy"] * 100:+.1f}%{trend}{ratio}</span>')
        else:
            note = (f"latest quarter {_qdate(c['latest_quarter'])}" if c.get("status") == "stale" and c.get("latest_quarter")
                    else c.get("note", ""))
            cos.append(f'<span class="capex-co capex-off"><b>{c["ticker"]}</b> {c.get("status", "missing")}: '
                       f'{_h.escape(note)} · not included</span>')
    flows = "".join(f'<div class="capex-chip"><b>{x}</b> → {y}</div>' for x, y in CAPEX_FLOWS)
    return f"""<div class="capex-strip{"" if cx.get("available") else " insufficient"}" id="capex-card">
  <div class="cx-top">
    <div class="capex-lbl">HYPERSCALER CAPEX (LAST REPORTED QUARTERS)</div>
    <a class="cx-link" href="{DATACENTER_URL}">Detail by sub-layer: datacenter.raydar.fi →</a>
  </div>
  <div class="cx-main"><div>{head}{sup}</div>{chart}</div>
  <div class="capex-cos">{"".join(cos)}</div>
  <div class="cx-flows-lbl">Where AI capex typically flows · general context, not this quarter's allocation</div>
  <div class="capex-chips">{flows}<div class="capex-chip"><b>Cloud</b> is the spender · AI software and security aren't direct recipients</div></div>
  <div class="capex-caveat">Reported cash capex, backward-looking · context only, not part of any score</div>
  <details class="cx-details"><summary>Details</summary>
    <p>Capex is a demand signal for the whole chain. It doesn't show which layer needs the most, and it isn't part of any score. The supply side is the highest-scoring of Energy, Semicon, HBM memory and Data center today.</p>
    <p>Each company's arrow is its own YoY this quarter vs the previous quarter's, ±5 pp. Free cash flow here = operating cash flow − capex, as filed; single-quarter operating cash flow is seasonal (taxes, working capital), so the last four quarters are shown too.</p>
    <p>Company guidance isn't included. Figures are cash capex as filed with the SEC; headline figures in company releases or the press can differ, for example by including finance leases. The four hyperscalers' last reported quarters are summed and compared with the same quarters a year earlier; a company without the comparable quarter is named and left out.</p>
  </details>
</div>
"""


# "What changed" and "Data gaps" in the scores card (Ray, 2026-11-02).
# Display-only. changes.py builds the list from scores_detail.jsonl.
DATA_GAP_DAYS = 150   # quarter older than this: ~91 days in the quarter + up to 60 days to file


def _sday(iso: str) -> str:
    d = datetime.date.fromisoformat(iso)
    return f"{d:%a} {d:%b} {d.day}"


def _changes_html(ch: dict | None) -> str:
    import html as _h
    import changes as _changes
    if not ch or not ch.get("available"):
        return ""
    since = _sday(ch["prev_session"])
    rule = (f"Generated from the stored record of each session's last run, compared with the previous session's. "
            f"Layer colour and confirmation-state changes are listed as they are. A company's rating or colour "
            f"change is listed only if its score moved at least {_changes.MIN_SCORE_MOVE:.0f} points (run-to-run "
            f"news noise is 1–2 points) or it reported a new quarter. Also: new or cleared hype and divergence "
            f"flags, and newly reported quarters. Nothing is compared across a scoring-method change.")
    if ch.get("method_break"):
        body = f'<div class="wc-head">No comparison with {since}: the scoring method changed.</div>'
    elif not ch["items"]:
        body = f'<div class="wc-head">No changes since {since}.</div>'
    else:
        n = len(ch["items"])
        # Chips beyond two rows are hidden by wchFit() until "Show all" is opened.
        body = (f'<div class="wc-head">What changed since {since} · {n} change{"s" if n != 1 else ""}</div>'
                f'<div class="wch-chips" id="wch-chips">{"".join(_change_chip(i) for i in ch["items"])}</div>'
                f'<details class="wc-more" id="wch-all" hidden><summary>Show all ({n})</summary></details>')
    return (f'<div class="wc-box wch-box">{body}<details class="wc-more"><summary>How this list is made</summary>'
            f'<div class="wc-rule">{rule}</div></details></div>')


WCH_COLOR = {"Red": "#E24B4A", "Orange": "#EF9F27", "Green": "#639922", "Blue": "#378ADD"}   # the layer pills' colours (CC)
WCH_RANK = {"A": 3, "B": 2, "C": 1}


def _change_chip(i) -> str:
    """One "What changed" item as a chip: layer context, colour pills, flag
    icons, rating arrows. The plain-text line is its accessible label and
    title. Clicking opens the layer's expanded card."""
    import html as _h
    if isinstance(i, str):                      # a saved result from before the chips (tools/replay.py)
        return f'<span class="wch-chip">{_h.escape(i)}</span>'
    esc = _h.escape

    def dot(c):
        return (f'<span class="wch-dot" style="background:{WCH_COLOR.get(c, "#B4B2A9")}" title="{esc(c or "")}">'
                f'<span class="wch-sr">{esc(c or "")}</span></span>')

    def colors():
        return f'{dot(i["color_from"])}<span class="wch-to">→</span>{dot(i["color_to"])}' if i.get("color_from") else ""

    who = f'{esc(i["layer_name"])} · <b>{esc(i["ticker"])}</b>' if i.get("ticker") else f'<b>{esc(i["layer_name"])}</b>'
    k = i["kind"]
    if k == "layer":
        st = lambda s: esc(s.replace(" " + (i["color_to"] or ""), ""))   # "Confirmed Orange" -> "Confirmed": the dot shows the colour
        what = colors() if i.get("color_from") else f'{dot(i["color_to"])} {st(i["state_from"])} → {st(i["state_to"])}'
    elif k == "flag":
        icon = ('<span class="wch-div">⚡</span> divergence' if i["flag"] == "divergence"
                else '<span class="wch-hype">⚠</span> hype')
        what = f'{icon} <span class="{"wch-new" if i["new"] else "wch-cleared"}">{"new" if i["new"] else "cleared"}</span>'
    elif k == "company":
        what = colors()
        if i.get("rating_from") or i.get("rating_to"):
            up = WCH_RANK.get(i.get("rating_to"), 0) > WCH_RANK.get(i.get("rating_from"), 0)
            arrow = f'<span class="{"wch-up" if up else "wch-down"}">{"▲" if up else "▼"}</span>'
            what += f' <span class="wch-rt">{esc(i.get("rating_from") or "—")}{arrow}{esc(i.get("rating_to") or "—")}</span>'
    else:
        what = f'new quarter {_qdate(i["quarter"])}'
    return (f'<button type="button" class="wch-chip wch-{k}" onclick="openLayer(\'{esc(i["layer"] or "")}\')" '
            f'title="{esc(i["text"])}" aria-label="{esc(i["text"])}. Open the layer">{who} {what}</button>')


# data_missing field -> what Data gaps says. growth_curr, growth_prev and
# news_velocity have their own lines (acceleration, news feed).
GAP_NAMES = {
    "price":            "price not available",
    "price_act":        "daily price change not measured",
    "price_30d_return": "30-day return not measured",
    "price_momentum":   "price momentum not measured",
    "vol_spike":        "trading volume ratio not measured",
    "gross_margin":     "gross margin not available",
    "gm_delta":         "margin change not measured",
    "analyst_upgrades": "analyst ratings not available",
    "short_int_change": "short interest not available",
}


def _gaps_html(scored_data: dict, market_data: dict, session_date, fetch_issues: dict = None) -> str:
    """One consolidated list: companies whose fetch failed (outside their
    layer score), acceleration not measured, a quarter older than
    DATA_GAP_DAYS, missing fields. One quiet line when there are none."""
    today = session_date.date() if isinstance(session_date, datetime.datetime) else session_date
    raw = {t.get("ticker"): t for ts in (market_data or {}).values() for t in (ts or []) if isinstance(t, dict)}
    rows, total, measured = [], 0, 0
    issues = fetch_issues or {}
    for lid, syms in (issues.get("failed_companies") or {}).items():
        for sym in syms:
            rows.append(f"{sym}: fetch failed this run — not in the {LAYER_NAMES.get(lid, (lid,))[0]} layer score")
    for sym in issues.get("failed_ticker_feeds") or []:
        rows.append(f"{sym}: news feed failed this run (news count missing)")
    for url in issues.get("failed_generic_feeds") or []:
        rows.append(f"News feed failed this run: {url.split('/')[2] if '//' in url else url}")
    for lid in scored_data:
        for t in scored_data[lid].get("all_tickers", []):
            total += 1
            sym, r = t.get("ticker"), raw.get(t.get("ticker"), {})
            miss = [m for m in (r.get("data_missing") or []) if m not in ("growth_prev", "growth_curr", "news_velocity")]
            if t.get("fund_delta") is None:
                why = ("no revenue growth figure" if r.get("growth_curr") is None
                       else "no year-on-year figure for the previous quarter")
                rows.append(f"{sym}: acceleration not measured ({why})")
            else:
                measured += 1
            q = r.get("growth_quarter")
            if q and (today - datetime.date.fromisoformat(q)).days > DATA_GAP_DAYS:
                rows.append(f"{sym}: latest quarter {_qdate(q)}, {(today - datetime.date.fromisoformat(q)).days} days old")
            if miss:
                rows.append(f"{sym}: " + ", ".join(GAP_NAMES.get(m, m.replace("_", " ") + " not available") for m in miss))
    if not rows:
        return f'<div class="gaps-ok">No data gaps this run · {measured} of {total} measured</div>'
    return ('<div class="gaps-box"><div class="wc-head">Data gaps this run</div>'
            + "".join(f'<div class="wc-item">{r}</div>' for r in rows)
            + f'<div class="wc-rule">Acceleration measured for {measured} of {total} companies. A quarter counts as '
              f'old after {DATA_GAP_DAYS} days.</div></div>')


def _errata_note_html(today) -> str:
    """The dated errata note, while its last session is in the heat trail."""
    age = (today - datetime.date.fromisoformat(ERRATA_NOTE_LAST)).days
    if not 0 < age < HEAT_TRAIL_DAYS:
        return ""
    return (f'<div class="fetch-note" style="margin-bottom:8px;color:#5F5E5A">'
            f'<strong>December 7–15, 2026:</strong> {ERRATA_NOTE}</div>')


def method_boundary(history: list):
    """The last session stored under an older METHOD_VERSION (date), or None."""
    old = [e["date"] for e in history if e.get("date") and e.get("method") != METHOD_VERSION]
    return datetime.date.fromisoformat(max(old)) if old else None


def regime_label(scored_data: dict, macro_data: dict) -> str:
    """The market regime and multiplier the scores actually used.

    Every scored ticker carries the engine's "regime" and "multiplier", so
    the page reads them instead of re-deriving its own rule (which used to
    disagree: VIX 25 alone showed "Neutral" while scores got 1.0x). Only when
    nothing was scored does it ask the engine's rule for this macro data.
    Ported from RayDar-DataCenter (ledger R71).
    """
    applied = {(r.get("regime"), r.get("multiplier"))
               for layer in scored_data.values() for r in (layer.get("all_tickers") or [])
               if r.get("regime") is not None}
    if not applied:
        from score_engine import ScoreEngine
        applied = {ScoreEngine(macro_data).get_macro_multiplier([])[::-1]}
    if len(applied) > 1:
        raise ValueError(f"scores used more than one market regime in one run: {sorted(applied)}")
    regime, mult = applied.pop()
    if regime.startswith("Unknown"):
        return f"Market regime: {regime}"
    return f"Market regime: {regime} · scores × {mult:.2f}"


def generate_dashboard(scored_data: dict, analysis: str, macro_data: dict, session_date,
                       market_data: dict = None, radar_data: list = None, track: dict = None,
                       capex: dict = None, changes: dict = None, fetch_issues: dict = None) -> str:
    if market_data is None:
        market_data = {}
    if radar_data is None:
        radar_data  = []

    # Extract One Action ticker for track record
    action_ticker = ""
    try:
        import re
        match = re.search(r'Company[:\s]+\*?\*?([A-Z]{1,5})', analysis)
        if match:
            action_ticker = match.group(1)
    except Exception:
        pass
    save_scores_history(scored_data, session_date, action_ticker)

    prev_date, yesterday = get_yesterday_scores(scored_data, session_date)
    full_history = valid_scores_history()
    # No comparison across methods: if the previous stored session was scored
    # under another method, no "was Red" badges, score deltas or rating arrows.
    by_date      = {e.get("date"): e for e in full_history}
    method_break = bool(prev_date) and (by_date.get(prev_date) or {}).get("method") != METHOD_VERSION
    if method_break:
        prev_date, yesterday = None, {}
    # The last session stored under an older method marks the change.
    boundary  = method_boundary(full_history)
    today_s   = session_date.date() if isinstance(session_date, datetime.datetime) else session_date
    method_note_html = ""
    if boundary and 0 <= (today_s - boundary).days <= METHOD_NOTE_DAYS:
        method_note_html = (f'<div class="fetch-note" style="margin-bottom:8px;color:#5F5E5A">'
                            f'<strong>Methodology change after the {boundary:%b} {boundary.day} close:</strong> {METHOD_NOTE}</div>')
    now          = datetime.datetime.now()
    errata_note_html = _errata_note_html(now.date())
    date_str     = now.strftime("%A, %B %d %Y")
    time_str     = now.strftime("%H:%M")
    datetime_str = f"{date_str} · {time_str} UTC"
    session_date_long = session_date.strftime("%A, %B %d")
    # The delta is labelled with the session it's compared against, not the
    # current one. %-d (no leading zero) is glibc-only — the day is built
    # manually so this renders the same on the Linux runner and on Windows.
    prev_session  = datetime.date.fromisoformat(prev_date) if prev_date else None
    prev_label    = f"{prev_session.strftime('%a %b')} {prev_session.day}" if prev_session else ""
    fetch_note   = f"Data: close of {session_date_long} · fetched {time_str} UTC · Quarterly financials are the latest reported quarter and can be several months old"
 
    # A missing macro input is None (fetch_macro's data_missing), never a
    # default: its card shows "—" / "No data".
    vix        = macro_data.get("vix")
    yield_ch   = macro_data.get("yield_10y_change")
    nasdaq_raw = macro_data.get("nasdaq_vs_spx_20d")
    nasdaq_r   = nasdaq_raw * 100 if nasdaq_raw is not None else None

    reg_lbl = regime_label(scored_data, macro_data)

    missing_col = "#888780"
    vix_disp    = f"{vix:.1f}" if vix is not None else "—"
    vix_note    = ("Low fear" if vix < 20 else "Elevated") if vix is not None else "No data"
    vix_col     = ("#C0DD97" if vix < 20 else "#FAC775") if vix is not None else missing_col
    yield_disp  = f"{yield_ch:+.1f}" if yield_ch is not None else "—"
    yield_note  = f"bps · {'falling' if yield_ch < 0 else 'rising'}" if yield_ch is not None else "No data"
    yield_col   = ("#C0DD97" if yield_ch < 0 else "#FAC775") if yield_ch is not None else missing_col
    nasdaq_disp = f"{nasdaq_r:+.1f}%" if nasdaq_r is not None else "—"
    nasdaq_note = ("Tech leading" if nasdaq_r > 0 else "Tech lagging") if nasdaq_r is not None else "No data"
    nasdaq_col  = ("#C0DD97" if nasdaq_r > 0 else "#FAC775") if nasdaq_r is not None else missing_col
 
    layers_js              = _chain_js_data(scored_data, market_data, yesterday, session_date)
    radar_js               = _radar_js_data(radar_data)
    history_js             = _history_js_data(full_history, scored_data)
    # track_record.build() output (main computes it: it fetches closes).
    track_js               = json.dumps(track or {"current": [], "old": []})
    capex_html             = _capex_html(capex, scored_data)
    changes_html           = _changes_html(changes)
    gaps_html              = _gaps_html(scored_data, market_data, session_date, fetch_issues)
    main_sections_js, action_js = _analysis_sections(analysis)
    has_yesterday          = "true" if yesterday else "false"
    method_break_js        = "true" if method_break else "false"
 
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1.0">
<title>RayDar — AI value chain intelligence · {datetime_str}</title>
<meta name="description" content="{SITE_DESCRIPTION}">
<meta property="og:title" content="{SITE_TITLE}">
<meta property="og:description" content="{SITE_DESCRIPTION}">
<meta property="og:type" content="website">
<meta property="og:url" content="{SITE_URL}">
<meta property="og:image" content="{SITE_URL}og-image.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="627">
<meta property="og:image:alt" content="{OG_IMAGE_ALT}">
<meta name="twitter:card" content="summary_large_image">
<link rel="icon" href="favicon.svg" type="image/svg+xml">
<link rel="icon" href="favicon.png" type="image/png" sizes="32x32">
<link rel="apple-touch-icon" href="apple-touch-icon.png">
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;
      background:#0E1628;color:#1A1A1A;min-height:100vh;padding:0 0 32px}}
.stale-banner{{background:#FCEBEB;color:#791F1F;border-bottom:2px solid #E24B4A;padding:10px 16px;font-size:13px;line-height:1.45;text-align:center}}
.stale-banner[hidden]{{display:none}}
.hero{{background:linear-gradient(135deg,#08081A 0%,#0C1A3A 30%,#1A0830 60%,#0A0818 100%);
       padding:22px 24px 20px;position:relative;overflow:hidden}}
.hero-laser{{position:absolute;top:0;left:0;right:0;height:3px;
             background:linear-gradient(90deg,transparent 0%,transparent 10%,#534AB7 28%,#85B7EB 45%,#ffffff 50%,#85B7EB 55%,#534AB7 72%,transparent 90%,transparent 100%);
             opacity:0.9}}
.hero-glow{{position:absolute;top:0;left:10%;right:10%;height:40px;
            background:radial-gradient(ellipse at 50% 0%,rgba(133,183,235,0.45) 0%,rgba(83,74,183,0.2) 40%,transparent 75%)}}
.hero-grid{{display:none}}
.hero-accent{{position:absolute;bottom:-40px;right:-40px;width:200px;height:200px;
              background:radial-gradient(circle,rgba(60,52,137,0.15) 0%,transparent 70%)}}
.hero-top{{display:flex;justify-content:space-between;align-items:center;
           margin-bottom:14px;position:relative;flex-wrap:wrap;gap:8px}}
.hero-title{{font-size:22px;color:#fff;line-height:1.2;letter-spacing:-0.3px}}
.hero-sub{{font-size:11px;color:#3A4460;margin-top:3px}}
.reg-pill{{font-size:11px;font-weight:500;padding:5px 14px;border-radius:20px;
           border:1px solid rgba(255,255,255,.3);color:#fff;
           background:rgba(255,255,255,.15);cursor:pointer;position:relative}}
.reg-pill:hover .reg-tooltip,.reg-pill:focus .reg-tooltip{{display:block}}
.reg-tooltip{{display:none;position:absolute;top:calc(100% + 8px);right:0;
              background:#1A1A1A;color:#F8F8F7;font-size:10px;line-height:1.6;
              padding:10px 12px;border-radius:6px;width:260px;z-index:200;
              font-weight:400;box-shadow:0 4px 16px rgba(0,0,0,.4);text-align:left}}
.reg-tooltip::before{{content:"";position:absolute;bottom:100%;right:16px;
                      border:5px solid transparent;border-bottom-color:#1A1A1A}}
.reg-tooltip b{{color:#97C459}}
.hm-grid{{display:grid;grid-template-columns:repeat(4,1fr);gap:6px;position:relative}}
.hm-card{{background:rgba(255,255,255,.07);border:0.5px solid rgba(133,183,235,0.2);
          border-radius:8px;padding:5px 12px 6px}}
.hm-lbl{{font-size:9px;color:#85B7EB;margin-bottom:1px;letter-spacing:.06em;font-weight:500}}
.hm-val{{font-size:14px;font-weight:500;color:#fff;line-height:1.1}}
.hm-note{{font-size:9px;margin-top:1px;line-height:1.1}}
.body{{padding:16px 16px 0;margin-top:0;position:relative;
       background:linear-gradient(180deg,#0E1628 0%,#101C32 40%,#13182A 75%,#0F1420 100%);
       min-height:100vh}}
.card{{background:white;border:0.5px solid #E0DFDC;border-radius:12px;
       padding:16px;margin-bottom:12px}}
.card-label{{font-size:10px;font-weight:500;color:#888780;
             letter-spacing:.05em;margin-bottom:12px}}
.card-title{{font-size:20px;font-weight:700;color:#0C1A3A;
             letter-spacing:-0.01em;margin-bottom:0}}
.fetch-note{{font-size:10px;color:#B4B2A9;margin-top:4px}}
.capex-strip{{background:linear-gradient(135deg,#1A1830,#0F1A2E);border:1px solid rgba(175,169,236,0.35);
             border-radius:10px;padding:14px 16px;margin-bottom:12px;color:#E8E6DF}}
.capex-strip.insufficient{{border-style:dashed}}
.capex-lbl{{font-size:10px;font-weight:500;color:#AFA9EC;letter-spacing:.06em}}
.cx-top{{display:flex;justify-content:space-between;align-items:baseline;gap:8px;flex-wrap:wrap;margin-bottom:8px}}
.cx-link{{font-size:11px;color:#85B7EB;text-decoration:none;font-weight:500}}
.cx-main{{display:grid;grid-template-columns:1fr auto;gap:16px;align-items:center;margin-bottom:10px}}
.capex-dir{{font-size:22px;font-weight:600;line-height:1.15;display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}}
.cx-pp{{font-size:13px;font-weight:400;color:#C8D4E8}}
.capex-meta{{font-size:13px;color:#C8D4E8;margin-top:4px}}
.cx-supply{{font-size:12px;color:#C8D4E8;margin-top:8px}}
.cx-fund{{font-size:12px;color:#C8D4E8;margin-top:6px;line-height:1.5}}
.wc-box,.gaps-box{{border:0.5px solid #E0DFDC;background:#FBFAF7;border-radius:6px;padding:8px 12px;margin-bottom:8px;
                   font-size:11px;color:#444441;line-height:1.6}}
.gaps-box{{border-color:#EF9F27;background:#FAEEDA;margin:10px 0 0}}
.wc-head{{font-weight:600;color:#1A1A1A;margin-bottom:2px}}
.wc-more summary{{cursor:pointer;color:#185FA5;font-weight:500;margin-top:2px;width:max-content}}
.wc-rule{{color:#5F5E5A;font-size:10px;margin-top:4px}}
.gaps-ok{{font-size:10px;color:#5F5E5A;margin-top:10px}}
.hedge-chip{{display:block;width:max-content;max-width:100%;font-size:9px;background:#FAEEDA;color:#633806;padding:1px 6px;border-radius:4px;margin:3px 0}}
.hedge-chip[open]{{width:auto}}
.hedge-chip summary{{cursor:pointer;list-style:none}}
.hedge-chip summary::-webkit-details-marker{{display:none}}
.hedge-chip summary::after{{content:" ▾"}}
.hedge-chip[open] summary::after{{content:" ▴"}}
.hc-short{{display:none}}
.hc-more{{padding:3px 0 2px;line-height:1.4;font-size:10px}}
@media(max-width:768px){{.hc-long{{display:none}}.hc-short{{display:inline}}}}
.wch-box{{background:#FFFFFF;border-left:3px solid #7F77DD}}
.wch-chips{{display:flex;gap:6px;flex-wrap:wrap;margin:4px 0 2px}}
.wch-chip{{display:inline-flex;align-items:center;gap:4px;background:#F8F8F7;border:0.5px solid #D3D1C7;border-radius:8px;
          padding:3px 9px;font:inherit;font-size:11px;color:#444441;cursor:pointer;max-width:100%;text-align:left}}
.wch-chip b{{color:#1A1A1A;font-weight:600}}
.wch-chip:hover{{border-color:#7F77DD}}
.wch-chip:focus-visible{{outline:2px solid #534AB7;outline-offset:1px}}
.wch-x{{display:none}}
.wch-dot{{display:inline-block;width:10px;height:10px;border-radius:50%;box-shadow:0 0 0 1px rgba(0,0,0,.55);flex-shrink:0}}
.wch-sr{{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}}
.wch-to{{color:#5F5E5A}}
.wch-up{{color:#27500A}}
.wch-down{{color:#A32D2D}}
.wch-div{{color:#3C3489}}
.wch-hype{{color:#854F0B}}
.wch-new{{font-weight:600;color:#1A1A1A}}
.wch-cleared{{color:#5F5E5A}}
.cx-sub{{color:#9AA8C4}}
.cx-chart-lbl{{font-size:9px;color:#9AA8C4;letter-spacing:.04em;margin-bottom:4px;text-align:center}}
.cx-bars{{display:flex;align-items:flex-end;gap:10px;height:92px}}
.cx-col{{display:flex;flex-direction:column;align-items:center;justify-content:flex-end;gap:3px;min-width:48px}}
.cx-val{{font-size:11px;color:#E8E6DF;font-weight:500}}
.cx-bar{{width:26px;border-radius:3px 3px 0 0;background:#534AB7}}
.cx-bar.cx-last{{background:#85B7EB}}
.cx-bar.cx-neg{{background:#F09595}}
.cx-q{{font-size:10px;color:#9AA8C4}}
.capex-cos{{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px}}
.capex-co{{background:rgba(255,255,255,.06);border:0.5px solid rgba(175,169,236,0.3);border-radius:8px;
          padding:4px 9px;font-size:11px;color:#C8D4E8}}
.capex-co b{{color:#fff}}
.capex-off{{border-color:#EF9F27;color:#FAC775}}
.cx-flows-lbl{{font-size:10px;color:#9AA8C4;margin-bottom:6px}}
.capex-chips{{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:8px}}
.capex-chip{{background:rgba(255,255,255,.06);border:0.5px solid rgba(175,169,236,0.3);
            border-radius:8px;padding:6px 10px;font-size:11px;color:#C8D4E8}}
.capex-chip b{{color:#fff}}
.capex-caveat{{font-size:11px;color:#9AA8C4;line-height:1.5}}
.cx-details{{margin-top:6px;font-size:11px;color:#C8D4E8;line-height:1.55}}
.cx-details summary{{cursor:pointer;color:#85B7EB;font-weight:500;padding:4px 0;width:max-content}}
.cx-details p{{margin:6px 0 0}}
.layer{{flex:1;min-width:120px;width:148px;border:1.5px solid;border-radius:10px;display:flex;flex-direction:column;
        padding:11px 10px;cursor:pointer;transition:transform .1s,box-shadow .1s}}
.layer:hover{{transform:translateY(-2px)}}
.chain-arrow{{display:flex;align-items:center;padding:20px 3px 0;flex-shrink:0}}
.lyr-pill{{font-size:9px;font-weight:500;padding:2px 8px;border-radius:10px;
           display:inline-block;margin-bottom:6px}}
.lyr-name{{font-size:11px;font-weight:500;color:#1A1A1A;margin-bottom:2px;line-height:1.3;
           height:calc(2 * 1.3em);overflow:hidden}}
/* Layer card: fixed rows so names, scores and ticker lists line up across
   cards; only .lyr-flags grows, and .lyr-bottom is pinned to the card foot. */
.lyr-top{{display:flex;align-items:center;flex-wrap:nowrap;gap:3px;height:20px;
          overflow:hidden;white-space:nowrap;margin-bottom:6px}}
.lyr-meta-main{{line-height:1.3;height:calc(2 * 1.3em);overflow:hidden;margin-bottom:6px}}
.lyr-ratings{{display:flex;gap:3px;flex-wrap:nowrap;overflow:hidden;height:17px;margin-bottom:4px}}
.lyr-flags{{display:flex;flex-direction:column;gap:2px;margin-bottom:6px}}
.lyr-flags .lyr-meta{{margin-bottom:0}}
.lyr-bottom{{margin-top:auto}}
.lyr-score{{font-size:28px;font-weight:500;line-height:1;margin:5px 0 2px}}
.lyr-delta{{font-size:10px;margin-bottom:4px;display:flex;align-items:center;gap:4px}}
.lyr-bar{{height:3px;border-radius:2px;background:rgba(0,0,0,.08);margin-bottom:8px}}
.lyr-fill{{height:3px;border-radius:2px}}
.lyr-meta{{font-size:10px;color:#888780;margin-bottom:8px}}
.lyr-tickers{{border-top:1px solid rgba(0,0,0,.06);padding-top:7px;
              display:flex;flex-direction:column;gap:4px}}
.lyr-tk{{display:flex;justify-content:space-between;font-size:10px;font-weight:500}}
.lyr-deepdive{{display:flex;align-items:center;justify-content:center;gap:5px;
              font-size:11px;font-weight:700;color:#fff;text-decoration:none;
              margin-top:8px;padding:7px 8px;border-radius:6px;
              background:linear-gradient(135deg,#0C1A3A,#3C3489);
              box-shadow:0 0 0 1px rgba(133,183,235,0.35),0 0 10px rgba(83,74,183,0.4);
              transition:box-shadow .15s}}
.lyr-deepdive:hover{{box-shadow:0 0 0 1px rgba(133,183,235,0.7),0 0 16px rgba(83,74,183,0.7)}}
.expand{{border:0.5px solid #E0DFDC;border-radius:10px;padding:14px;
         margin-top:10px;background:#F8F8F7;display:none}}
.expand.open{{display:block}}
.ex-hdr{{display:flex;justify-content:space-between;align-items:center;margin-bottom:10px}}
.ex-title{{font-size:13px;font-weight:500;color:#1A1A1A}}
.ex-btn{{font-size:11px;padding:4px 10px;border:0.5px solid #E0DFDC;
         border-radius:6px;background:white;cursor:pointer;color:#1A1A1A}}
.ex-grid{{display:grid;grid-template-columns:repeat(2,1fr);gap:8px}}
.ex-tk{{background:white;border:0.5px solid #E0DFDC;border-radius:8px;padding:10px}}
.ex-sym{{font-size:13px;font-weight:500;color:#1A1A1A}}
.ex-name{{font-size:10px;color:#888780;margin:2px 0 6px}}
.ex-row{{display:flex;justify-content:space-between;font-size:10px;margin-bottom:2px}}
.ex-lbl{{color:#888780}}
.heat-grid{{display:grid;grid-template-columns:56px repeat(7,1fr);
            gap:3px;align-items:center;margin-top:14px}}
.heat-lbl{{font-size:10px;color:#888780;text-align:right;padding-right:8px}}
.hbtn{{font-size:12px;font-weight:500;padding:5px 14px;border:none;border-radius:5px;
       background:transparent;color:#378ADD;cursor:pointer;transition:all .15s}}
.hbtn:hover{{background:white;color:#0C447C}}
.active-hbtn{{background:white!important;color:#0C447C!important;font-weight:600!important;
              box-shadow:0 1px 4px rgba(12,68,124,.2)}}
.heat-day{{font-size:9px;color:#B4B2A9;text-align:center}}
.heat-cell{{height:18px;border-radius:3px}}
.as-wrap{{display:flex;flex-direction:column;gap:0}}
.as{{padding:12px 0;border-bottom:0.5px solid #E0DFDC}}
.as:last-child{{border-bottom:none}}
.as-hdr{{display:flex;align-items:center;gap:10px;margin-bottom:6px}}
.as-icon{{width:26px;height:26px;border-radius:6px;background:#F1EFE8;
          display:flex;align-items:center;justify-content:center;
          font-size:13px;flex-shrink:0}}
.as-title{{font-size:13px;font-weight:500;color:#1A1A1A}}
.as-body{{font-size:12px;color:#5F5E5A;line-height:1.65;padding-left:36px}}
.action-card{{background:linear-gradient(135deg,#E6F1FB,#EEEDFE);
              border:1px solid #AFA9EC;border-radius:10px;
              padding:14px;margin-bottom:12px}}
.action-lbl{{font-size:9px;font-weight:500;color:#534AB7;
             letter-spacing:.06em;margin-bottom:5px}}
.action-title{{font-size:14px;font-weight:500;color:#26215C;margin-bottom:6px}}
.action-body{{font-size:12px;color:#3C3489;line-height:1.6}}
.meth-trigger{{display:flex;justify-content:space-between;align-items:center;
               cursor:pointer;padding:14px 16px;background:#E6F1FB;
               border:2px solid #378ADD;border-radius:10px;margin-bottom:4px;
               transition:background .15s;box-shadow:0 2px 6px rgba(55,138,221,.15)}}
.meth-trigger:hover{{background:#D4E8F7}}
.meth-body{{display:none;background:white;border:0.5px solid #E0DFDC;
            border-radius:10px;padding:14px;margin-bottom:12px}}
.meth-body.open{{display:block}}
.mc{{padding:8px 10px;border-radius:7px;border:0.5px solid;margin-bottom:6px}}
.mc-name{{font-size:11px;font-weight:500;margin-bottom:3px}}
.mc-desc{{font-size:10px;line-height:1.5}}
.sigs{{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-bottom:12px}}
.sig{{border:0.5px solid #E0DFDC;border-radius:8px;padding:10px}}
.sig-icon{{width:22px;height:22px;border-radius:5px;display:flex;align-items:center;
           justify-content:center;font-size:12px;margin-bottom:6px}}
.sig-name{{font-size:11px;font-weight:500;color:#1A1A1A;margin-bottom:4px}}
.sig-items{{font-size:10px;color:#5F5E5A;line-height:1.7}}
.override{{background:#F8F8F7;border-left:2px solid #B4B2A9;border-radius:0 6px 6px 0;
           padding:8px 10px;font-size:10px;color:#5F5E5A;line-height:1.6;margin-bottom:12px}}
.ip-note{{font-size:10px;color:#B4B2A9;text-align:center;line-height:1.6}}
.div-flag{{display:inline-flex;align-items:center;gap:4px;background:#FFF3CD;
           border:0.5px solid #EF9F27;border-radius:4px;padding:2px 6px;
           font-size:9px;font-weight:500;color:#633806;cursor:pointer;
           margin-top:4px;position:relative}}
.div-flag:hover .div-tooltip,.div-flag:focus .div-tooltip{{display:block}}
.div-tooltip{{display:none;position:absolute;bottom:calc(100% + 6px);left:0;
              background:#1A1A1A;color:#F8F8F7;font-size:10px;line-height:1.5;
              padding:8px 10px;border-radius:6px;width:220px;z-index:100;
              font-weight:400;box-shadow:0 4px 12px rgba(0,0,0,.3)}}
.div-tooltip::after{{content:"";position:absolute;top:100%;left:12px;
                     border:5px solid transparent;border-top-color:#1A1A1A}}
.rating-A{{background:#EAF3DE;color:#27500A;border:0.5px solid #639922;font-weight:600}}
.rating-B{{background:#E6F1FB;color:#0C447C;border:0.5px solid #378ADD;font-weight:600}}
.rating-C{{background:#FAEEDA;color:#633806;border:0.5px solid #EF9F27;font-weight:600}}
.rating-D{{background:#FCEBEB;color:#791F1F;border:0.5px solid #E24B4A;font-weight:600}}
.rating-badge{{font-size:10px;padding:1px 6px;border-radius:4px;display:inline-block}}
.radar-card{{background:white;border:0.5px solid #E0DFDC;border-radius:8px;
             padding:10px 12px;display:flex;flex-direction:column;gap:6px}}
.radar-rank{{font-size:10px;font-weight:500;color:#888780}}
.radar-sym{{font-size:14px;font-weight:500;color:#1A1A1A}}
.radar-name{{font-size:10px;color:#888780;margin-bottom:2px}}
.radar-bar-wrap{{height:4px;background:#F1EFE8;border-radius:2px;margin:4px 0}}
.radar-bar{{height:4px;border-radius:2px;background:linear-gradient(90deg,#534AB7,#E24B4A)}}
.radar-meta{{display:flex;gap:8px;flex-wrap:wrap;font-size:10px;color:#5F5E5A}}
.radar-conf-HIGH{{color:#27500A;font-weight:500}}
.radar-conf-MEDIUM{{color:#633806;font-weight:500}}
.radar-conf-LOW{{color:#888780}}
.radar-traj{{font-size:12px;letter-spacing:2px}}
.ticker-band{{background:#05050F;border-top:0.5px solid rgba(83,74,183,0.35);border-bottom:none;
              overflow:hidden;padding:5px 0;position:relative;z-index:10}}
.ticker-scroll{{display:flex;white-space:nowrap;animation:ticker-move 28s linear infinite}}
.ticker-scroll:hover{{animation-play-state:paused}}
.t-item{{display:inline-flex;align-items:center;gap:6px;padding:0 18px;
         font-size:11px;color:#85B7EB;border-right:0.5px solid #1A3A5C;flex-shrink:0}}
.t-sym{{color:white;font-weight:500}}
.t-up{{color:#97C459}}.t-dn{{color:#E24B4A}}.t-neu{{color:#888780}}
@keyframes ticker-move{{0%{{transform:translateX(0)}}100%{{transform:translateX(-50%)}}}}
.signal-bars{{display:flex;align-items:flex-end;justify-content:center;
              gap:3px;height:28px;margin-top:12px}}
.sbar{{width:4px;border-radius:2px;animation:sbar-pulse 1.4s ease-in-out infinite}}
@keyframes sbar-pulse{{0%,100%{{opacity:.2;transform:scaleY(.35)}}50%{{opacity:1;transform:scaleY(1)}}}}
.footer{{font-size:12px;color:#8A9AB8;text-align:center;margin-top:16px;
         padding:20px 16px;border-top:1px solid rgba(255,255,255,0.06);
         background:#080812;border-radius:8px;line-height:2.0}}
.footer-cobhc{{font-size:12px;color:#C8D4E8;font-weight:500;margin-top:6px;
              letter-spacing:.02em}}
.footer-cobhc span{{color:#E24B4A;font-style:italic}}
.pdf-btn{{display:inline-flex;align-items:center;gap:6px;background:rgba(255,255,255,.15);
          border:1px solid rgba(255,255,255,.3);color:#fff;font-size:11px;font-weight:500;
          padding:5px 14px;border-radius:20px;cursor:pointer;transition:background .15s}}
.pdf-btn:hover{{background:rgba(255,255,255,.25)}}
@media print{{
  .pdf-btn,.meth-trigger,.meth-body,.expand{{display:none!important}}
  .hero{{-webkit-print-color-adjust:exact;print-color-adjust:exact}}
  .card{{break-inside:avoid;page-break-inside:avoid}}
  body{{padding:0}}
  .layer{{min-width:100px}}
}}
@media(max-width:768px){{
  .hero{{padding:14px 12px 16px}}
  .hero-title{{font-size:15px}}
  .hero-title span:first-child{{font-size:22px!important}}
  .hero-title span:last-child{{font-size:11px!important}}
  .hero-sub{{font-size:10px}}
  .hm-grid{{grid-template-columns:1fr 1fr;gap:5px}}
  .hm-val{{font-size:13px}}
  .hm-lbl,.hm-note{{font-size:9px}}
  .body{{padding:8px 8px 0;margin-top:0}}
  .card{{padding:10px 8px;border-radius:8px;margin-bottom:8px}}
  .card-label{{font-size:9px;margin-bottom:6px}}
  .card-title{{font-size:16px}}
  .layer{{min-width:120px;max-width:150px;padding:8px 7px}}
  .lyr-score{{font-size:20px}}
  .lyr-name{{font-size:9px}}
  .lyr-pill{{font-size:8px;padding:1px 5px}}
  .lyr-meta{{font-size:9px}}
  .lyr-tk{{font-size:9px}}
  .lyr-delta span{{font-size:9px}}
  .heat-grid{{grid-template-columns:40px repeat(7,1fr);gap:2px;margin-top:10px}}
  .heat-lbl{{font-size:9px;padding-right:4px}}
  .heat-day{{font-size:8px}}
  .heat-cell{{height:13px}}
  .heat-grid--dense{{gap:1px}}
  .as-title{{font-size:12px}}
  .as-body{{font-size:11px;padding-left:28px;line-height:1.5}}
  .as-icon{{width:20px;height:20px;font-size:11px}}
  .as{{padding:10px 0}}
  .action-card{{padding:10px}}
  .action-title{{font-size:12px}}
  .action-body{{font-size:11px;line-height:1.5}}
  .meth-trigger{{padding:8px 10px}}
  .sigs{{grid-template-columns:1fr}}
  #bottleneck-strip{{font-size:10px;padding:5px 8px;gap:5px}}
  .footer{{font-size:9px}}
  .pdf-btn{{font-size:9px;padding:3px 8px}}
  .reg-pill{{font-size:9px;padding:3px 8px}}
  .ex-grid{{grid-template-columns:1fr 1fr}}
  .hero-top{{gap:6px}}
  #hero-chain-status{{flex-wrap:wrap}}
  #hero-chain-status > div{{min-width:calc(33.3% - 1px);flex:none}}

  /* Swipeable sub-layer row (mobile only; desktop #chain is untouched).
     Peek-width cards (80vw) are the primary swipe cue since mobile
     browsers hide scrollbars; scroll-snap makes each swipe land cleanly
     on a card. #chain .layer's specificity (id+class) overrides the
     bare .layer rule above without needing !important. */
  #chain{{display:flex;overflow-x:auto;scroll-snap-type:x mandatory;
         -webkit-overflow-scrolling:touch;gap:10px;
         margin:0 -8px;padding:2px 8px 6px;scroll-padding-left:8px}}
  #chain .layer{{flex:0 0 80vw;max-width:80vw;min-width:0;scroll-snap-align:start}}
  .chain-arrow{{display:none}} /* doesn't fit naturally at 80vw card width */
  .chain-fade{{position:absolute;top:0;right:0;bottom:6px;width:32px;
              background:linear-gradient(90deg,rgba(255,255,255,0) 0%,#fff 100%);
              pointer-events:none;opacity:1;transition:opacity .15s}}
  .chain-fade.hidden{{opacity:0}}
}}
@media(min-width:769px){{
  .chain-fade{{display:none}} /* desktop: row never overflows, no fade needed */
}}
@media(max-width:768px){{
  #radar-grid{{grid-template-columns:repeat(2,1fr)!important}}
  .cx-main{{grid-template-columns:1fr}}
  .capex-dir{{font-size:18px}}
  .cx-pp{{font-size:12px}}
  .cx-bars{{justify-content:space-around}}
}}
@media(max-width:380px){{
  .hm-grid{{grid-template-columns:1fr 1fr}}
  .layer{{min-width:110px}}
  .hero-title span:first-child{{font-size:20px!important}}
  .hero-title span:last-child{{font-size:10px!important}}
  #hero-chain-status > div{{min-width:calc(50% - 1px)}}
}}
</style>
</head>
<body>
<div class="stale-banner" id="stale-banner" role="alert" hidden></div>
 
<div class="hero">
  <div class="hero-laser"></div>
  <div class="hero-glow"></div>
  <div class="hero-grid"></div>
  <div class="hero-accent"></div>
  <div class="hero-top">
    <div>
      <div class="hero-title" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        <span style="font-size:30px;font-weight:500;letter-spacing:-1px">Ray<span style="color:#85B7EB;font-weight:300">Dar</span></span>
        <span style="width:5px;height:5px;border-radius:50%;background:#E24B4A;flex-shrink:0;display:inline-block;margin-top:6px"></span>
        <span style="font-size:14px;font-weight:400;background:linear-gradient(90deg,#85B7EB,#AFA9EC,#85B7EB);-webkit-background-clip:text;-webkit-text-fill-color:transparent;background-clip:text;letter-spacing:0.08em;opacity:0.95">AI value chain intelligence</span>
      </div>
      <div class="hero-sub" style="color:#8A9AB8;font-size:11px;margin-top:3px">{datetime_str}</div>
    </div>
    <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
      <button class="pdf-btn" onclick="window.print()">↓ PDF</button>
      <div class="reg-pill" tabindex="0">{reg_lbl}
        <div class="reg-tooltip">
          <b>What is Market Regime?</b><br><br>
          A systemic filter applied to all layer scores. Reflects the overall macro environment for AI investments today.<br><br>
          <b>Risk-On</b> — no risk signal and at most one neutral one. Scores at full strength.<br>
          <b>Neutral</b> — some macro stress. Scores dampened.<br>
          <b>Risk-Off</b> — broad macro stress. Scores dampened strongly.<br><br>
          Signals used: VIX · 10Y yield change · NASDAQ vs S&amp;P 500<br><br>
          <b>Rule applied:</b> Risk-Off (scores × 0.65) needs two risk signals: VIX above 30, 10Y yield up more than 100 bps over 20 sessions, NASDAQ more than 5 percentage points behind the S&amp;P 500 over its last 20 closes. Neutral (× 0.85) needs one risk signal or two neutral ones: VIX above 20, yield up more than 50 bps, NASDAQ more than 2 percentage points behind. Otherwise Risk-On (× 1.00). A missing signal doesn't vote.
        </div>
      </div>
    </div>
  </div>
  <div class="hm-grid" style="margin-bottom:12px">
    <div class="hm-card">
      <div class="hm-lbl">VIX</div>
      <div class="hm-val">{vix_disp}</div>
      <div class="hm-note" style="color:{vix_col}">{vix_note}</div>
    </div>
    <div class="hm-card">
      <div class="hm-lbl">10Y YIELD CHANGE</div>
      <div class="hm-val">{yield_disp}</div>
      <div class="hm-note" style="color:{yield_col}">{yield_note}</div>
    </div>
    <div class="hm-card">
      <div class="hm-lbl">NASDAQ VS S&P</div>
      <div class="hm-val">{nasdaq_disp}</div>
      <div class="hm-note" style="color:{nasdaq_col}">{nasdaq_note}</div>
    </div>
    <div class="hm-card">
      <div class="hm-lbl">LAYERS SCORED</div>
      <div class="hm-val">{len(scored_data)}</div>
      <div class="hm-note" style="color:#85B7EB">{sum(len(market_data.get(l,[])) for l in scored_data)} tickers</div>
    </div>
  </div>
  <div id="hero-chain-status" style="position:relative;display:flex;gap:1px;background:rgba(255,255,255,0.04);border-radius:8px;overflow:hidden;margin-top:12px"></div>
</div>
 
<div class="ticker-band">
  <div class="ticker-scroll" id="top-ticker"></div>
</div>
<div class="body">
{capex_html}
 
<div class="card">
  <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px">
    <div class="card-title">AI value chain — signal scores</div>
    <div style="display:flex;gap:12px;font-size:10px;color:#8A9AB8;align-items:center;flex-wrap:wrap">
      <span><span style="display:inline-block;width:7px;height:7px;border-radius:50%;background:#E24B4A;margin-right:4px"></span>Hot / bottleneck</span>
      <span><span style="display:inline-block;width:7px;height:7px;border-radius:50%;background:#EF9F27;margin-right:4px"></span>Emerging</span>
      <span><span style="display:inline-block;width:7px;height:7px;border-radius:50%;background:#639922;margin-right:4px"></span>Neutral / healthy</span>
      <span><span style="display:inline-block;width:7px;height:7px;border-radius:50%;background:#378ADD;margin-right:4px"></span>Cooling</span>
    </div>
  </div>
  <div class="fetch-note" style="margin-bottom:8px;color:#6A7A9A">{fetch_note}</div>
  {method_note_html}
  {errata_note_html}
  <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:6px;flex-wrap:wrap">
    <div id="bottleneck-strip" style="display:flex;align-items:center;gap:8px;padding:8px 12px;
         border-radius:6px;background:#F8F8F7;border:0.5px solid #E0DFDC;
         font-size:11px;color:#5F5E5A;flex-wrap:wrap;flex:1"></div>
    <button onclick="toggleAbout()" style="font-size:12px;font-weight:500;
            padding:8px 16px;border:1.5px solid #378ADD;border-radius:6px;
            background:#E6F1FB;color:#0C447C;cursor:pointer;white-space:nowrap;
            flex-shrink:0;display:flex;align-items:center;gap:6px"
            id="about-btn">ℹ️ About this dashboard</button>
  </div>
  {changes_html}
  <div id="about-section" style="display:none;background:#F8F8F7;border:0.5px solid #E0DFDC;
       border-radius:8px;padding:14px;margin-bottom:10px;font-size:12px;color:#5F5E5A;line-height:1.7">
    <div style="font-size:13px;font-weight:500;color:#1A1A1A;margin-bottom:10px">About this dashboard</div>
    <p style="margin-bottom:8px">A daily signal dashboard tracking the AI supply chain — from power plants to software — showing where bottlenecks and risks are building.</p>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:10px">
      <div style="background:white;border-radius:6px;padding:8px 10px;border:0.5px solid #E0DFDC">
        <div style="font-size:11px;font-weight:500;color:#1A1A1A;margin-bottom:4px">🔴 Hot / Bottleneck</div>
        <div style="font-size:11px">Strongest bottleneck signal: layer score above 65. Colours hold until the score moves 10 points past the threshold.</div>
      </div>
      <div style="background:white;border-radius:6px;padding:8px 10px;border:0.5px solid #E0DFDC">
        <div style="font-size:11px;font-weight:500;color:#1A1A1A;margin-bottom:4px">🟠 Emerging</div>
        <div style="font-size:11px">Building momentum toward a bottleneck: layer score 45–65.</div>
      </div>
      <div style="background:white;border-radius:6px;padding:8px 10px;border:0.5px solid #E0DFDC">
        <div style="font-size:11px;font-weight:500;color:#1A1A1A;margin-bottom:4px">🟢 Neutral / Healthy</div>
        <div style="font-size:11px">Layer score 25–45. Growing, no strong bottleneck signal.</div>
      </div>
      <div style="background:white;border-radius:6px;padding:8px 10px;border:0.5px solid #E0DFDC">
        <div style="font-size:11px;font-weight:500;color:#1A1A1A;margin-bottom:4px">🔵 Cooling</div>
        <div style="font-size:11px">Layer score below 25, or year-over-year revenue growth down more than 5 points at every company in the layer.</div>
      </div>
    </div>
    <div style="font-size:11px;font-weight:500;color:#1A1A1A;margin-bottom:6px">Warning flags</div>
    <p style="margin-bottom:4px"><strong>⚡ Narrative ahead of fundamentals</strong> — The layer's top-scoring company is in the news, but its revenue growth is slowing or barely accelerating.</p>
    <p style="margin-bottom:10px"><strong>hype</strong> badge on a company — Price up more than 15% in 30 days while revenue grows under 10%, or more than 20 points ahead of its layer peers while revenue growth slows, or up 15% or more and at least 10 points ahead of the NASDAQ while year-over-year revenue growth fell more than 5 points. Lowers that company's rating to C. It doesn't change the layer's colour.</p>
    <p style="margin-bottom:10px"><strong>revenue up, price down</strong> badge on a company — Revenue YoY accelerated more than 5 percentage points last quarter while the price fell 15% or more in 30 days and at least 10 points more than the NASDAQ. Two readings: the market may be pricing a risk that reported revenue doesn't show yet, or the price may have fallen further than the revenue trend implies. Not a recommendation. It changes no score, colour or rating.</p>
    <div style="font-size:11px;font-weight:500;color:#1A1A1A;margin-bottom:6px">Data sources (updated daily)</div>
    <p style="margin-bottom:2px">Stock prices &amp; fundamentals — Yahoo Finance · Revenue, capex and cash flow — SEC EDGAR filings, cross-checked with Yahoo Finance · News signals — CNBC, MarketWatch, Yahoo Finance company headlines · AI analysis — Google Gemini 2.5</p>
    <p style="margin-top:8px;font-size:10px;color:#B4B2A9">Quarterly financials are the latest reported quarter and can be several months old · Not financial advice · Always do your own research</p>
  </div>
  <div id="chain-wrap" style="position:relative">
    <div style="display:flex;align-items:stretch;gap:0" id="chain"></div>
    <div id="chain-fade" class="chain-fade"></div>
  </div>
  <div id="expand-area"></div>
  <div style="margin-top:14px">
    <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:12px">
      <div style="display:flex;align-items:center;gap:10px">
        <div style="display:flex;gap:3px;background:#E6F1FB;border-radius:8px;padding:4px;border:1.5px solid #378ADD">
          <button onclick="setHeatDays(7)"  id="hbtn-7"  class="hbtn active-hbtn">7d</button>
          <button onclick="setHeatDays(30)" id="hbtn-30" class="hbtn">30d</button>
          <button onclick="setHeatDays(90)" id="hbtn-90" class="hbtn">90d</button>
        </div>
        <div style="font-size:10px;font-weight:500;color:#888780" id="heat-label">Signal heat trail</div>
      </div>
    </div>
    <div class="heat-grid" id="heat"></div>
  </div>
  {gaps_html}
</div>
 
<div class="card">
  <div class="card-label">Daily analysis — Gemini 2.5-flash · {time_str}</div>
  <div class="as-wrap" id="analysis"></div>
</div>
 
<div class="card" id="radar-card" style="display:none">
  <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px">
    <div class="card-label" style="margin-bottom:0">🚀 <strong>RayDar</strong> — Next Nvidia Top 5 today</div>
    <span style="font-size:10px;color:#888780" id="radar-count">Multi-quarter acceleration</span>
  </div>
  <div style="font-size:11px;color:#5F5E5A;margin-bottom:10px">
    Ranked by multi-quarter revenue acceleration (year-over-year growth, each quarter vs the one before),
    latest growth, gross margin, analyst coverage and price momentum. Only companies with 6+ quarters of revenue are ranked.
    <span style="color:#B4B2A9"> · Lower analyst coverage scores higher; this dashboard hasn't tested whether that predicts returns.</span>
  </div>
  <div style="display:grid;grid-template-columns:repeat(5,1fr);gap:8px" id="radar-grid"></div>
  <div id="radar-unmeasured" style="font-size:10px;color:#888780;margin-top:8px"></div>
  <div id="wildcard-section" style="display:none;margin-top:14px;padding-top:14px;border-top:0.5px solid #E0DFDC">
    <div style="display:flex;align-items:center;gap:8px;margin-bottom:8px">
      <span style="font-size:16px">🃏</span>
      <span style="font-size:13px;font-weight:600;color:#1A1A1A;letter-spacing:.02em">WILDCARD</span>
      <span style="font-size:11px;color:#888780">— under the radar</span>
    </div>
    <div id="wildcard-card"></div>
  </div>
</div>
 
<div class="action-card" id="action"></div>
<div id="track-record" style="display:none;margin-bottom:12px;
     background:white;border:0.5px solid #E0DFDC;border-radius:10px;padding:14px">
  <div style="font-size:10px;font-weight:500;color:#888780;letter-spacing:.04em;margin-bottom:10px">
    📊 SIGNAL TRACK RECORD — last 5
  </div>
  <div id="track-rows"></div>
  <div style="font-size:10px;color:#B4B2A9;margin-top:8px;line-height:1.5">
    Return from the close of the session a signal was first shown to the close of its last session (or the latest close while active),
    split-adjusted, against the NASDAQ over the same sessions. Not a trading record. Not financial advice.
  </div>
</div>
 
<div class="meth-trigger" onclick="toggleMeth()">
  <div style="display:flex;align-items:center;gap:8px">
    <span style="font-size:12px;font-weight:500;color:#1A1A1A">How to read this dashboard</span>
    <span style="font-size:10px;padding:1px 7px;border:0.5px solid #E0DFDC;border-radius:8px;color:#888780">methodology</span>
  </div>
  <span style="font-size:11px;color:#B4B2A9" id="marrow">▾</span>
</div>
<div class="meth-body" id="meth-body">
  <div style="font-size:11px;font-weight:500;color:#1A1A1A;margin-bottom:8px">What the colors mean</div>
  <div class="mc" style="background:#FCEBEB;border-color:#E24B4A">
    <div class="mc-name" style="color:#791F1F">Red — current bottleneck</div>
    <div class="mc-desc" style="color:#A32D2D">Layer score above 65 (market-cap weighted), held above 55 on 2 of the last 3 sessions. A score above 80 turns Red at once. The strongest bottleneck signal in the chain right now.</div>
  </div>
  <div class="mc" style="background:#FAEEDA;border-color:#EF9F27">
    <div class="mc-name" style="color:#633806">Orange — emerging</div>
    <div class="mc-desc" style="color:#854F0B">Layer score 45–65: building momentum toward a bottleneck.</div>
  </div>
  <div class="mc" style="background:#EAF3DE;border-color:#639922">
    <div class="mc-name" style="color:#27500A">Green — neutral / healthy</div>
    <div class="mc-desc" style="color:#3B6D11">Layer score 25–45: growing, no strong bottleneck signal.</div>
  </div>
  <div class="mc" style="background:#E6F1FB;border-color:#378ADD">
    <div class="mc-name" style="color:#0C447C">Blue — cooling</div>
    <div class="mc-desc" style="color:#185FA5">Layer score below 25, or year-over-year revenue growth down more than 5 points at every company in the layer.</div>
  </div>
  <div style="font-size:10px;color:#5F5E5A;line-height:1.6;margin:4px 0 8px">
    Colours are held: a layer keeps its colour from recent sessions until its score moves more than
    10 points past that colour's threshold (Red holds down to 55, Orange down to 35), so a layer can
    show a colour outside its score band.
  </div>
  <div style="background:#F8F8F7;border-left:2px solid #378ADD;border-radius:0 6px 6px 0;
              padding:8px 10px;font-size:10px;color:#5F5E5A;line-height:1.6;margin-top:4px">
    <strong>Note on AI Security layer:</strong> Security companies (CRWD, PANW, S, OKTA) are steady
    compounders, not hardware bottlenecks. A Blue/Green Security layer is normal and
    healthy. Watch for Orange/Red only during major breach cycles or regulatory shifts.
  </div>
  <div style="font-size:11px;font-weight:500;color:#1A1A1A;margin:12px 0 8px">Three signal categories</div>
  <div class="sigs">
    <div class="sig">
      <div class="sig-icon" style="background:#EAF3DE">F</div>
      <div class="sig-name">Fundamentals</div>
      <div class="sig-items">Revenue growth acceleration<br>Revenue growth level<br>Gross margin expansion</div>
    </div>
    <div class="sig">
      <div class="sig-icon" style="background:#FCEBEB">C</div>
      <div class="sig-name">Constraint signal</div>
      <div class="sig-items">News headline velocity<br>Capex vs operating cash flow</div>
    </div>
    <div class="sig">
      <div class="sig-icon" style="background:#E6F1FB">S</div>
      <div class="sig-name">Smart money</div>
      <div class="sig-items">Volume vs average<br>Analyst buy ratings (30 days)<br>Short interest level<br>Price momentum</div>
    </div>
  </div>
  <div class="override"><strong>Fundamental override:</strong> A company whose year-over-year revenue growth fell more than 5 points between its last two quarters has its growth score capped, so it can't score Red on its own. A layer turns Blue when that holds for every company in it.</div>
  <div class="ip-note">This summary describes methodology categories only. Not financial advice.</div>
</div>
 
</div>
 
<div class="footer">
  <div><strong>RayDar</strong> · {datetime_str}</div>
  <div style="font-size:11px;color:#888780;margin-top:2px">
    Not financial advice · Always do your own research · Quarterly financials are the latest reported quarter and can be several months old
  </div>
  <div style="font-size:11px;color:#8A9AB8;margin-top:4px">
    Personal project by Miika Ray Wires · {f'<a href="{AUTHOR_LINKEDIN_URL}" target="_blank" rel="noopener" style="color:#85B7EB">LinkedIn</a>' if AUTHOR_LINKEDIN_URL else 'LinkedIn'}
  </div>
  <div class="footer-cobhc">
    ⚔️ Powered by COBHC · Built in Espoo, Finland ·
    <span>Are You Dead Yet?</span> — the market will tell you 🤘
  </div>
  <div class="signal-bars" id="signal-bars"></div>
</div>
 
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.js"></script>
<script>
const LAYERS       = {layers_js};
const MAIN_SECTIONS= {main_sections_js};
const ACTION       = {action_js};
const HAS_YESTERDAY= {has_yesterday};
const METHOD_BREAK = {method_break_js};
const PREV_SESSION = {json.dumps(prev_label)};
// Staleness banner (from RayDar-DataCenter, ledger R112). Decided in the visitor's browser, not at
// render time: when runs fail nothing is deployed, so only the browser knows
// how old the published data has become (DataCenter showed 4 Dec 2026
// as current from 8 to 16 Dec).
const DATA_SESSION  = {json.dumps(_date_key(session_date))};
const NYSE_HOLIDAYS = new Set({json.dumps(list(NYSE_HOLIDAYS))});
function shiftDay(iso, n) {{ const d = new Date(iso + "T12:00:00Z"); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); }}
function isTradingDay(iso) {{ const w = new Date(iso + "T12:00:00Z").getUTCDay(); return w !== 0 && w !== 6 && !NYSE_HOLIDAYS.has(iso); }}
function lastCompletedSession(now) {{
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-CA", {{timeZone: "America/New_York", year: "numeric", month: "2-digit",
    day: "2-digit", hour: "2-digit", hourCycle: "h23"}}).formatToParts(now).map(x => [x.type, x.value]));
  let iso = `${{p.year}}-${{p.month}}-${{p.day}}`;
  if (!(isTradingDay(iso) && +p.hour >= 16)) iso = shiftDay(iso, -1);
  while (!isTradingDay(iso)) iso = shiftDay(iso, -1);
  return iso;
}}
function sessionsBehind(dataIso, now) {{
  const last = lastCompletedSession(now);
  let n = 0, d = dataIso;
  for (let i = 0; d < last && i < 4000; i++) {{ d = shiftDay(d, 1); if (isTradingDay(d)) n++; }}
  return n;
}}
function showStaleBanner(now = new Date()) {{
  const el = document.getElementById("stale-banner");
  if (!el || !DATA_SESSION) return;
  const n = sessionsBehind(DATA_SESSION, now);
  if (n <= 1) {{ el.hidden = true; return; }}
  const day = new Date(DATA_SESSION + "T12:00:00Z").toLocaleDateString("en-US",
    {{weekday: "long", month: "long", day: "numeric", year: "numeric", timeZone: "UTC"}});
  el.innerHTML = `<strong>Out of date:</strong> these scores are from the close of ${{day}}. ` +
    `${{n}} newer US trading sessions have closed since, and the daily update hasn't published them.`;
  el.hidden = false;
}}
const RADAR        = {radar_js};
const HISTORY      = {history_js};
const TRACK_RECORD = {track_js};
 
const CC = {{
  Red:    {{bg:"#FCEBEB",border:"#E24B4A",pill:"#E24B4A",pft:"#FCEBEB",lbl:"Hot"}},
  Orange: {{bg:"#FAEEDA",border:"#EF9F27",pill:"#EF9F27",pft:"#FAEEDA",lbl:"Emerging"}},
  Green:  {{bg:"#EAF3DE",border:"#639922",pill:"#639922",pft:"#EAF3DE",lbl:"Neutral"}},
  Blue:   {{bg:"#E6F1FB",border:"#378ADD",pill:"#378ADD",pft:"#E6F1FB",lbl:"Cooling"}},
}};
 
let active = null;
 
function fmt(v, decimals=1) {{
  return (v >= 0 ? "+" : "") + v.toFixed(decimals);
}}
 
function deltaArrow(d) {{
  if (d === null || d === undefined) return "";
  const col   = d > 0 ? "#27500A" : d < 0 ? "#A32D2D" : "#888780";
  const arrow = d > 0 ? "▲" : d < 0 ? "▼" : "—";
  return `<span style="color:${{col}};font-size:10px">${{arrow}} ${{Math.abs(d).toFixed(1)}}</span>`;
}}
 
function colorChangeBadge(l) {{
  if (!HAS_YESTERDAY || !l.color_changed || !l.prev_color) return "";
  const prev = CC[l.prev_color] || CC.Green;
  return `<span style="font-size:9px;padding:1px 5px;border-radius:4px;
                        background:${{prev.bg}};color:${{prev.pill}};
                        border:0.5px solid ${{prev.pill}};margin-left:4px">was ${{prev.lbl}}</span>`;
}}
 
// l.earnings: the layer's real next-earnings dates within 14 days of the
// session (yfinance .calendar), soonest first. None known → no badge.
function getEarningsBadge(l) {{
  const e = l.earnings || [];
  if (!e.length) return "";
  const more = e.length > 1 ? ` +${{e.length - 1}}` : "";
  return `<span class="earn-badge" data-compact="📅 ${{e[0].date}}${{more}}" style="font-size:9px;padding:1px 5px;border-radius:4px;
                       background:#FFF3CD;color:#856404;border:0.5px solid #EF9F27;
                       margin-left:4px" title="Earnings: ${{e.map(x => x.sym + " " + x.date).join(", ")}}">
            📅 ${{e[0].sym}} earnings ${{e[0].date}}${{more}}</span>`;
}}
 
const sparkCharts = {{}};
 
function toggleTickerDetail(id) {{
  const el = document.getElementById(id);
  if (!el) return;
  const open = el.style.display === "none";
  document.querySelectorAll('[id^="tk-detail-"]').forEach(d => d.style.display = "none");
  Object.keys(sparkCharts).forEach(k => {{ try {{ sparkCharts[k].destroy(); }} catch(e) {{}} delete sparkCharts[k]; }});
  el.style.display = open ? "block" : "none";
  if (!open) return;
 
  const sym = id.replace(/^tk-detail-[^-]+-/, "");
  LAYERS.forEach(l => l.tickers.forEach(t => {{
    if (t.sym !== sym || !t.sparkline || t.sparkline.length < 5) return;
    const data  = t.sparkline;
    const mn    = Math.min(...data);
    const mx    = Math.max(...data);
    const range = mx - mn;
    const canvasWrap = document.getElementById("spark-wrap-" + sym);
    if (range < 1) {{
      if (canvasWrap) canvasWrap.innerHTML = '<div style="display:flex;align-items:center;justify-content:center;height:100%;font-size:11px;color:#B4B2A9;font-style:italic">Fetching 6-month history...</div>';
      return;
    }}
    const pad   = range * 0.12;
    const col   = t.ret30 == null ? "#888780" : t.ret30 >= 0 ? "#27500A" : "#A32D2D";
    const bgCol = t.ret30 == null ? "rgba(136,135,128,0.07)" : t.ret30 >= 0 ? "rgba(39,80,10,0.07)" : "rgba(163,45,45,0.07)";
    const today = new Date();
    const step  = Math.max(1, Math.floor(180 / data.length));
    const labels = data.map((_, i) => {{
      const d = new Date(today);
      d.setDate(d.getDate() - (data.length - 1 - i) * step);
      return d.toLocaleDateString("en", {{month:"short", day:"numeric"}});
    }});
    if (canvasWrap) canvasWrap.innerHTML = '<canvas id="spark-' + sym + '" style="width:100%;height:100%"></canvas>';
    setTimeout(() => {{
      const canvas = document.getElementById("spark-" + sym);
      if (!canvas) return;
      sparkCharts["spark-" + sym] = new Chart(canvas, {{
        type: "line",
        data: {{ labels, datasets: [{{ data, borderColor: col, borderWidth: 2, pointRadius: 0,
                 pointHoverRadius: 3, fill: true, backgroundColor: bgCol, tension: 0.35 }}] }},
        options: {{
          responsive: true, maintainAspectRatio: false,
          interaction: {{ mode:"index", intersect:false }},
          plugins: {{ legend:{{display:false}}, tooltip:{{ callbacks:{{
            label: c => "$" + c.parsed.y.toFixed(2), title: c => c[0].label }} }} }},
          scales: {{
            x: {{ display:true, ticks:{{maxTicksLimit:5,font:{{size:9}},color:"#888780",maxRotation:0}},
                  grid:{{display:false}}, border:{{display:false}} }},
            y: {{ display:true, min:mn-pad, max:mx+pad,
                  ticks:{{maxTicksLimit:4,font:{{size:9}},color:"#888780",callback:v=>"$"+Math.round(v)}},
                  grid:{{color:"rgba(0,0,0,0.04)"}}, border:{{display:false}} }}
          }},
          animation: {{ duration:500 }}
        }}
      }});
    }}, 80);
  }}));
}}
 
function getCompanyContext(sym, layerId) {{
  // Role only: no unsourced figures or superlatives (Ray, 2026-10-24). Figures
  // the pipeline has (e.g. gross margin) are shown from data on the card.
  const ctx = {{
    "CEG":"Constellation Energy operates nuclear and other power plants and sells electricity, including under long-term agreements with data-centre operators.",
    "VST":"Vistra operates natural gas, nuclear and other power plants and sells electricity; data-centre demand is one driver of power demand in its markets.",
    "PWR":"Quanta Services builds and maintains electric grid and power infrastructure, including the grid connections data centres need.",
    "GEV":"GE Vernova makes power generation and grid equipment, including transformers and switchgear that connect data centres to the grid. It was spun off from General Electric in April 2024.",
    "ETN":"Eaton makes electrical power distribution and backup equipment used inside data centres, such as power distribution units and UPS systems.",
    "NVDA":"Nvidia designs GPUs used for AI training and inference, plus networking and software for GPU clusters.",
    "AMD":"AMD designs CPUs and Instinct GPUs that compete with Nvidia in AI accelerators.",
    "AVGO":"Broadcom designs custom AI chips (ASICs) for large cloud customers and makes networking chips used to connect GPU clusters.",
    "ASML":"ASML makes lithography machines, including the EUV systems used to manufacture leading-edge chips.",
    "TSM":"TSMC is a contract chip manufacturer (foundry) making chips for Nvidia, AMD, Apple and others, including leading-edge AI accelerators.",
    "ARM":"Arm licenses processor designs and earns royalties on chips that use them, across phones, data centres and edge devices.",
    "CDNS":"Cadence makes electronic design automation (EDA) software and design IP used to design chips, including AI chips.",
    "MU":"Micron makes memory and storage: DRAM, including the high-bandwidth memory (HBM) used with AI accelerators, and NAND flash.",
    "WDC":"Western Digital makes hard disk drives (HDDs) for bulk data-centre storage. It spun off its flash business as Sandisk in February 2025.",
    "AMAT":"Applied Materials makes chip-manufacturing equipment, such as deposition and etch tools, used in memory and logic fabs.",
    "LRCX":"Lam Research makes wafer fabrication equipment, mainly etch and deposition tools, used heavily in memory production.",
    "VRT":"Vertiv makes power and thermal management equipment for data centres, including liquid cooling for high-density GPU racks.",
    "ANET":"Arista Networks makes high-speed Ethernet switches and software used in data centres, including AI cluster networks.",
    "EQIX":"Equinix operates colocation data centres and interconnection services worldwide.",
    "SMCI":"Super Micro Computer builds servers and rack-scale systems, including liquid-cooled GPU servers for AI.",
    "CSCO":"Cisco makes networking equipment, including data-centre switches and networking silicon, plus security and collaboration software.",
    "CIEN":"Ciena makes optical networking equipment that carries traffic between data centres.",
    "MSFT":"Microsoft runs the Azure cloud and sells AI services including Copilot, and is a partner and investor in OpenAI.",
    "GOOGL":"Alphabet runs Google Cloud, develops the Gemini models through Google DeepMind and designs its own TPU AI chips.",
    "AMZN":"Amazon runs AWS, which offers AI models through Bedrock and its own AI chips (Trainium, Inferentia).",
    "META":"Meta develops the Llama models and invests in AI data centres for its own products.",
    "PLTR":"Palantir sells data-analytics and AI platforms, including AIP, to governments and companies.",
    "NOW":"ServiceNow sells workflow-automation software with AI features to large enterprises.",
    "SNOW":"Snowflake runs a cloud data platform that companies use to store and prepare data, including for AI.",
    "CRM":"Salesforce sells CRM software and builds AI features and agents into it.",
    "DDOG":"Datadog sells monitoring and observability software for cloud infrastructure and applications, including AI workloads.",
    "CRWD":"CrowdStrike sells endpoint and cloud security software (the Falcon platform) that uses AI to detect threats.",
    "PANW":"Palo Alto Networks sells network, cloud and endpoint security products.",
    "S":"SentinelOne sells AI-based endpoint and cloud security software.",
    "OKTA":"Okta sells identity and access management software.",
  }};
  return ctx[sym] || `${{sym}} is a key player in the ${{layerId}} layer of the AI value chain.`;
}}
 
function toggleAbout() {{
  const sec = document.getElementById("about-section");
  const btn = document.getElementById("about-btn");
  const open = sec.style.display === "none";
  sec.style.display = open ? "block" : "none";
  btn.innerHTML = open ? "✕ Close" : "ℹ️ About this dashboard";
}}
 
function buildBottleneckStrip() {{
  const strip = document.getElementById("bottleneck-strip");
  if (!strip) return;
  const sorted    = [...LAYERS].sort((a,b) => b.score - a.score);
  const hotLayers = sorted.filter(l => l.color === "Red");
  const emerging  = sorted.find(l => l.color === "Orange");
  // Only a Blue (cooling) layer is "easing"; without one, say none rather
  // than naming the lowest-scoring layer, which may be Neutral or worse.
  const easing    = sorted.find(l => l.color === "Blue");
 
  let html = `<span style="color:#888780">Bottleneck${{hotLayers.length > 1 ? "s" : ""}}:</span>`;
  if (hotLayers.length > 0) {{
    hotLayers.forEach((l, i) => {{
      html += `<strong style="color:#E24B4A">${{l.n1}}</strong>`;
      if (i < hotLayers.length - 1) html += `<span style="color:#E24B4A;margin:0 2px">+</span>`;
    }});
  }} else {{
    html += `<strong style="color:#888780">none</strong>`;
  }}
  if (emerging) {{
    html += `<span style="color:#B4B2A9;margin:0 4px">→</span>`;
    html += `<span style="color:#888780">Emerging:</span>`;
    html += `<strong style="color:#EF9F27">${{emerging.n1}}</strong>`;
  }}
  html += `<span style="color:#B4B2A9;margin:0 4px">→</span>`;
  html += `<span style="color:#888780">Easing:</span>`;
  html += easing
    ? `<strong style="color:${{CC.Blue.border}}">${{easing.n1}}</strong>`
    : `<strong style="color:#888780">none</strong>`;
  strip.innerHTML = html;
}}

// Reusable mobile swipe-row pattern (see .chain-arrow/.chain-fade/#chain-wrap
// in the <style> block for the CSS half) — horizontally scroll-snapping row
// with a peek-width next card and an edge fade that hides once scrolled to
// the end. Self-contained: only touches #chain/#chain-fade by id.
function updateChainFade() {{
  const chain = document.getElementById("chain");
  const fade = document.getElementById("chain-fade");
  if (!chain || !fade) return;
  const atEnd = chain.scrollLeft + chain.clientWidth >= chain.scrollWidth - 4;
  fade.classList.toggle("hidden", atEnd);
}}

function buildChain() {{
  const wrap = document.getElementById("chain");
  wrap.innerHTML = "";
  LAYERS.forEach((l, idx) => {{
    const c   = CC[l.color] || CC.Green;
    const pct = Math.min(100, Math.round(l.score));
    const top3 = l.tickers.slice(0, 3);
    const tkHtml = top3.map(t => {{
      const col = t.ret30 == null ? "#888780" : t.ret30 >= 0 ? "#27500A" : "#A32D2D";
      const db  = t.delta_band === "accelerating" ? "▲" : t.delta_band === "decelerating" ? "▼" : t.delta_band === "unmeasured" ? "" : "—";
      const dc  = t.delta_band === "accelerating" ? "#27500A" : t.delta_band === "decelerating" ? "#A32D2D" : "#888780";
      return `<div class="lyr-tk">
        <span>${{t.sym}} <span style="color:${{dc}};font-size:9px" title="${{t.delta_band === "accelerating" ? "Revenue growth accelerating (last reported quarter)" : t.delta_band === "decelerating" ? "Revenue growth decelerating (last reported quarter)" : ""}}">${{db}}</span></span>
        <span style="color:${{col}}">${{t.ret30 != null ? fmt(t.ret30) + "%" : "—"}}</span>
      </div>`;
    }}).join("");
 
    const div = document.createElement("div");
    div.className = "layer";
    div.style.cssText = `background:${{c.bg}};border-color:${{c.border}};${{active===l.id?"box-shadow:0 0 0 2px "+c.border:""}}`;
    div.innerHTML = `
      <div class="lyr-top">
        <span class="lyr-pill" style="background:${{c.pill}};color:${{c.pft}};margin-bottom:0">${{c.lbl}}</span>
        ${{colorChangeBadge(l)}}${{getEarningsBadge(l)}}
      </div>
      <div class="lyr-name">${{l.n1}}<br><span style="color:#888780;font-weight:400">${{l.n2}}</span></div>
      <div class="lyr-score" style="color:${{c.border}}">${{l.score.toFixed(0)}}</div>
      <div class="lyr-delta">
        ${{HAS_YESTERDAY && l.delta_score !== null
          ? deltaArrow(l.delta_score) + "<span style='font-size:10px;color:#888780;margin-left:2px'>vs {prev_label}</span>"
          : METHOD_BREAK
            ? "<span style='font-size:10px;color:#B4B2A9'>no comparison: method changed</span>"
            : "<span style='font-size:10px;color:#B4B2A9'>first run</span>"}}
      </div>
      <div class="lyr-bar"><div class="lyr-fill" style="width:${{pct}}%;background:${{c.border}}"></div></div>
      <div class="lyr-meta lyr-meta-main">News ${{l.news_vel ?? "—"}} hits · <span title="Revenue acceleration of the layer's top-scoring company (YoY change vs the prior quarter), not price momentum">Rev. acceleration ${{l.momentum_label}}</span></div>
      <div class="lyr-ratings">
        ${{l.tickers.slice(0,3).map(t => `<span class="rating-badge rating-${{t.rating}}" style="font-size:9px;padding:1px 4px" title="${{t.sym}}: ${{t.delta_band==='unmeasured'?'B by default: acceleration not measured':t.rating==='A'?'A: accelerating more than 20 pp, as an Orange/Red company':t.rating==='C'?'C: hype flag, or YoY down more than 5 pp':'B: neither A nor C'}}">${{t.sym}} ${{t.rating}}</span>`).join("")}}
      </div>
      <div class="lyr-flags">
      ${{l.floor ? `<div class="lyr-meta">Score set by the leader floor (${{l.floor}}).</div>` : ""}}
      ${{l.unmeasured ? `<div class="lyr-meta">Acceleration not measured: ${{l.unmeasured.syms.join(", ")}} (${{Math.round(l.unmeasured.share * 100)}}% of layer)</div>` : ""}}
      ${{l.price_div && l.price_div.length ? `<div class="lyr-meta" style="color:#3C3489">Price down sharply while revenue accelerates: ${{l.price_div.join(", ")}}</div>` : ""}}
      ${{l.divergence ? `<div class="div-flag" tabindex="0">⚡ Narrative ahead of fundamentals
        <div class="div-tooltip">${{l.divergence_msg}}</div></div>` : ""}}
      </div>
      <div class="lyr-bottom">
        <div class="lyr-tickers">${{tkHtml}}</div>
        ${{l.deep_dive ? `<a href="${{l.deep_dive.url}}" target="_blank" rel="noopener" class="lyr-deepdive" onclick="event.stopPropagation()">${{l.deep_dive.label}} ↗</a>` : ""}}
      </div>`;
    div.onclick = () => {{ active = active === l.id ? null : l.id; buildChain(); buildExpand(); }};
    wrap.appendChild(div);
 
    if (idx < LAYERS.length - 1) {{
      const arrow = document.createElement("div");
      arrow.className = "chain-arrow";
      arrow.innerHTML = `<svg width="16" height="16" viewBox="0 0 16 16" fill="none">
        <path d="M3 8h10M9 4l4 4-4 4" stroke="#B4B2A9" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>
      </svg>`;
      wrap.appendChild(arrow);
    }}
  }});
  // A top row that overflows gets the compact earnings badge ("📅 Oct 26 +2";
  // the full list stays in its tooltip), so the row keeps one line.
  document.querySelectorAll("#chain .lyr-top").forEach(r => {{
    const b = r.querySelector(".earn-badge");
    if (b && r.scrollWidth > r.clientWidth) b.textContent = b.dataset.compact;
  }});
  buildBottleneckStrip();
  updateChainFade();
}}
 
function buildExpand() {{
  const area = document.getElementById("expand-area");
  if (!active) {{ area.innerHTML = ""; return; }}
  const l = LAYERS.find(x => x.id === active);
  const c = CC[l.color] || CC.Green;
 
  const cards = l.tickers.map(t => {{
    const rc    = t.ret30 == null ? "#888780" : t.ret30 >= 0 ? "#27500A" : "#A32D2D";
    const hyp   = t.hype ? `<span style="font-size:9px;background:#FAEEDA;color:#854F0B;padding:1px 5px;border-radius:4px;margin-left:4px">hype</span>` : "";
    const pdv   = t.price_div ? `<span style="font-size:9px;background:#EEEDFE;color:#3C3489;padding:1px 5px;border-radius:4px;margin-left:4px" title="Revenue YoY accelerated ${{fmt(t.price_div.accel_pp)}} pp while the price moved ${{fmt(t.price_div.ret30_pct)}}% in 30 days (NASDAQ ${{fmt(t.price_div.nasdaq_30d_pct)}}%). Two readings: the market may be pricing a risk that reported revenue doesn't show yet, or the price may have fallen further than the revenue trend implies. Not a recommendation.">revenue up, price down</span>` : "";
    const tIcon = t.delta_band === "accelerating" ? "▲" : t.delta_band === "decelerating" ? "▼" : "—";
    const tCol  = t.delta_band === "accelerating" ? "#27500A" : t.delta_band === "decelerating" ? "#A32D2D" : "#888780";
    const cardId = `tk-detail-${{l.id}}-${{t.sym}}`;
    const deepDive = `Give me a focused investment deep dive on ${{t.sym}} (${{t.name}}) in the context of the AI value chain. Cover: 1) What specific role does ${{t.sym}} play in AI infrastructure? 2) Latest revenue trend and whether growth is accelerating or decelerating. 3) Gross margin trend — is pricing power expanding? 4) The strongest bull case in one paragraph. 5) The main risk that would invalidate the bull case. 6) Compared to peers in the ${{l.n1}} layer, is ${{t.sym}} gaining or losing ground?`;
 
    return `<div class="ex-tk" style="cursor:pointer" onclick="toggleTickerDetail('${{cardId}}')">
      <div style="display:flex;align-items:center;justify-content:space-between">
        <div style="display:flex;align-items:center;gap:6px">
          <div class="ex-sym">${{t.sym}}</div>
          <span class="rating-badge rating-${{t.rating}}"
                title="${{t.rating_up ? 'Rating up from '+t.prev_rating+' since '+PREV_SESSION : t.rating_down ? 'Rating down from '+t.prev_rating+' since '+PREV_SESSION : 'Rating: '+t.rating}}"
          >${{t.rating}}</span>
          ${{t.rating_up ? `<span style="font-size:10px;color:#27500A;font-weight:600">↑ was ${{t.prev_rating}}</span>` : ""}}
          ${{t.rating_down ? `<span style="font-size:10px;color:#A32D2D;font-weight:600">↓ was ${{t.prev_rating}}</span>` : ""}}
          ${{hyp}}${{pdv}}
        </div>
        <span style="font-size:9px;color:#B4B2A9">tap for insight ↓</span>
      </div>
      <div class="ex-name">${{t.name}}</div>
      ${{t.hedge_marks ? `<details class="hedge-chip" onclick="event.stopPropagation()"><summary title="${{t.hedge_marks}}">
        <span class="hc-long">Revenue includes hedge marks; YoY can swing on them</span><span class="hc-short">Hedge marks in revenue</span></summary>
        <div class="hc-more">Revenue includes hedge marks; YoY can swing on them. ${{t.hedge_marks}}.</div></details>` : ""}}
      ${{t.run_rate ? `<div style="font-size:10px;font-weight:600;color:#27500A;margin:3px 0;
          padding:2px 6px;background:#EAF3DE;border-radius:4px;display:inline-block">
        Run rate $${{t.run_rate}}B/yr</div>` : ""}}
      <div class="ex-row"><span class="ex-lbl">Price</span><span>${{t.price != null ? "$" + t.price.toLocaleString() : "—"}}</span></div>
      <div class="ex-row"><span class="ex-lbl">30d return</span><span style="color:${{rc}}">${{t.ret30 != null ? fmt(t.ret30) + "%" : "—"}}</span></div>
      <div class="ex-row"><span class="ex-lbl">Revenue YoY</span><span>${{t.growth_yoy != null ? fmt(t.growth_yoy, 0) + "%" + (t.growth_q ? " · qtr ended " + t.growth_q : "") : "—"}}</span></div>
      <div class="ex-row"><span class="ex-lbl">YoY vs prior qtr</span><span style="color:${{tCol}}">${{t.delta_band === "unmeasured" || t.accel_pp == null ? "— not measured" : tIcon + " " + fmt(t.accel_pp) + " pp · " + t.delta_band}}</span></div>
      <div style="margin-top:6px;padding:5px 8px;border-radius:5px;
                  background:#F8F8F7;border-left:2px solid ${{t.forecast.color}}">
        <span style="font-size:10px;font-weight:500;color:${{t.forecast.color}}">
          ${{t.forecast.direction}} ${{t.rating}} → ${{t.forecast.target}}
        </span>
        <span style="font-size:10px;color:#888780;margin-left:6px">${{t.forecast.label}}</span>
      </div>
      <div id="${{cardId}}" style="display:none;margin-top:10px;padding-top:10px;
           border-top:0.5px solid #E0DFDC" onclick="event.stopPropagation()">
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px;margin-bottom:10px">
          ${{t.run_rate ? `<div style="background:#EAF3DE;border-radius:6px;padding:8px 10px;border:0.5px solid #639922">
            <div style="font-size:9px;color:#27500A;font-weight:500;margin-bottom:2px">REVENUE RUN RATE</div>
            <div style="font-size:16px;font-weight:500;color:#27500A">$${{t.run_rate}}B</div>
            <div style="font-size:9px;color:#3B6D11">annualized · latest quarter ×4</div>
          </div>` : ""}}
          ${{t.pct_of_high ? `<div style="background:#F8F8F7;border-radius:6px;padding:8px 10px;border:0.5px solid #E0DFDC">
            <div style="font-size:9px;color:#888780;font-weight:500;margin-bottom:2px">52W POSITION</div>
            <div style="font-size:16px;font-weight:500;color:#1A1A1A">${{t.pct_of_high}}%</div>
            <div style="font-size:9px;color:#888780">of 52-week high ($${{t.week52_high?.toFixed(0)}})</div>
            <div style="margin-top:4px;height:4px;background:#E0DFDC;border-radius:2px">
              <div style="height:4px;border-radius:2px;background:${{t.pct_of_high>80?'#E24B4A':t.pct_of_high>50?'#EF9F27':'#639922'}};width:${{t.pct_of_high}}%"></div>
            </div>
          </div>` : ""}}
        </div>
        <div style="font-size:10px;color:#888780;margin-bottom:4px;font-weight:500">6-month price trend</div>
        <div id="spark-wrap-${{t.sym}}" style="position:relative;width:100%;height:120px;margin-bottom:8px;background:#F8F8F7;border-radius:4px">
          <canvas id="spark-${{t.sym}}" style="width:100%;height:100%" role="img" aria-label="${{t.sym}} 6-month price chart"></canvas>
        </div>
        <div style="font-size:10px;color:#888780;margin-bottom:4px;font-weight:500">Strategic role in AI chain</div>
        <div style="font-size:10px;color:#5F5E5A;line-height:1.6;margin-bottom:8px">${{getCompanyContext(t.sym, l.id)}}${{t.gross_margin_pct != null ? ` Gross margin (Yahoo Finance, latest quarter): ${{t.gross_margin_pct.toFixed(1)}}%.` : ""}}</div>
        <button onclick="sendPrompt('${{deepDive}}')"
                style="width:100%;padding:7px;border:1px solid #378ADD;border-radius:6px;
                       background:#E6F1FB;color:#0C447C;font-size:11px;font-weight:500;cursor:pointer">
          🔍 Deep dive with Claude ↗
        </button>
      </div>
    </div>`;
  }}).join("");
 
  area.innerHTML = `<div class="expand open" style="border-color:${{c.border}}">
    <div class="ex-hdr">
      <div class="ex-title">${{l.n1}} ${{l.n2}} — ${{c.lbl}} · score ${{l.score.toFixed(1)}}</div>
    </div>
    <div class="ex-grid">${{cards}}</div>
  </div>`;
}}
 
// "What changed" chips (render._changes_html): a chip opens its layer's
// expanded card; chips beyond two rows wait behind "Show all".
function openLayer(id) {{
  if (!LAYERS.some(l => l.id === id)) return;
  active = id; buildChain(); buildExpand();
  const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  document.getElementById("expand-area").scrollIntoView({{block: "start", behavior: reduce ? "auto" : "smooth"}});
}}
function wchFit() {{
  const box = document.getElementById("wch-chips"), all = document.getElementById("wch-all");
  if (!box || !all) return;
  const chips = [...box.children];
  chips.forEach(c => c.classList.remove("wch-x"));
  if (all.open) return;
  const tops = [...new Set(chips.map(c => c.offsetTop))].sort((a, b) => a - b);
  const hidden = tops.length > 2 ? chips.filter(c => c.offsetTop > tops[1]) : [];
  hidden.forEach(c => c.classList.add("wch-x"));
  all.hidden = hidden.length === 0;
}}
document.addEventListener("DOMContentLoaded", () => {{
  const all = document.getElementById("wch-all");
  if (all) all.addEventListener("toggle", wchFit);
  wchFit();
}});
window.addEventListener("resize", wchFit);

function colorFromName(c) {{
  return {{Red:"#E24B4A",Orange:"#EF9F27",Green:"#97C459",Blue:"#B5D4F4"}}[c] || "#E8E6DF";
}}
 
let currentHeatDays = 7;
 
function setHeatDays(days) {{
  currentHeatDays = days;
  [7,30,90].forEach(d => {{
    const btn = document.getElementById("hbtn-"+d);
    if (btn) btn.className = "hbtn" + (d===days ? " active-hbtn" : "");
  }});
  const lbl = document.getElementById("heat-label");
  if (lbl) lbl.textContent = `Signal heat trail · last ${{days}} days`;
  buildHeat();
}}
 
function buildHeat() {{
  const g = document.getElementById("heat");
  if (!g) return;
  g.innerHTML = "";
  const days    = currentHeatDays;
  const slice   = HISTORY.days.slice(HISTORY.days.length - days);
  // 30 and 90 days shrink to the card's width instead of widening the page
  // on phones (90 days was 433px too wide at 360px; RayDar-DataCenter 06b2163).
  const cellMin = days<=7?"32px":"0px";
  g.style.gridTemplateColumns = `56px repeat(${{days}}, minmax(${{cellMin}},1fr))`;
  g.classList.toggle("heat-grid--dense", days > 7);
 
  g.appendChild(document.createElement("div"));
  const showEvery = days<=7?1:days<=30?5:15;
  slice.forEach((day,i) => {{
    const d = document.createElement("div");
    d.className = "heat-day";
    d.style.fontSize = days>30?"7px":"9px";
    d.textContent = i%showEvery===0 ? day.short : "";
    g.appendChild(d);
  }});
 
  const displaySlice = days === 7
    ? slice.filter(day => day.excluded || HISTORY.layer_ids.some(lid => day.layers[lid] && day.layers[lid] !== "none"))
    : slice;
 
  if (days === 7 && displaySlice.length !== slice.length) {{
    g.style.gridTemplateColumns = `56px repeat(${{displaySlice.length}}, minmax(32px,1fr))`;
    g.innerHTML = "";
    g.appendChild(document.createElement("div"));
    displaySlice.forEach((day,i) => {{
      const d = document.createElement("div");
      d.className = "heat-day";
      d.style.fontSize = "9px";
      d.textContent = day.short;
      g.appendChild(d);
    }});
  }}
 
  LAYERS.forEach((l, li) => {{
    const lbl = document.createElement("div");
    lbl.className = "heat-lbl";
    lbl.textContent = l.n1;
    g.appendChild(lbl);
    displaySlice.forEach((day) => {{
      const cell = document.createElement("div");
      cell.className = "heat-cell";
      cell.style.height = days>30?"13px":"18px";
      const realColor = day.layers[l.id];
      let displayColor;
      if (realColor && realColor !== "none") {{
        displayColor = colorFromName(realColor);
        cell.title = `${{l.n1}} · ${{day.label}} · ${{realColor}}`;
      }} else {{
        displayColor = "#EDEAE0";
        cell.title = `${{l.n1}} · ${{day.label}} · ${{day.excluded ? "excluded: " + day.excluded : "no data"}}`;
      }}
      if (day.method_boundary) {{
        cell.style.borderRight = "2px dashed #888780";
        cell.title += " · scoring method changed after this day — later colours aren't comparable";
      }}
      cell.style.background = displayColor;
      g.appendChild(cell);
    }});
  }});
}}
 
function buildAnalysis() {{
  const wrap = document.getElementById("analysis");
  wrap.innerHTML = MAIN_SECTIONS.map(s => `
    <div class="as">
      <div class="as-hdr">
        <div class="as-icon">${{s.title.slice(0,2)}}</div>
        <div class="as-title">${{s.title}}</div>
      </div>
      <div class="as-body">${{s.body}}</div>
    </div>`).join("");
  if (ACTION) {{
    document.getElementById("action").innerHTML = `
      <div class="action-lbl">ONE SIGNAL TO WATCH</div>
      <div class="action-title">${{ACTION.title}}</div>
      <div class="action-body">${{ACTION.body}}</div>`;
  }}
}}
 
function buildRadar() {{
  const grid = document.getElementById("radar-grid");
  const card = document.getElementById("radar-card");
  const count = document.getElementById("radar-count");
  if (!RADAR || !RADAR.top5 || RADAR.top5.length === 0) {{ card.style.display="none"; return; }}
  card.style.display = "block";
 
  const LAYER_SHORT = {{energy:"⚡",compute:"💻",memory:"🧠",infra:"🏗️",cloud:"☁️",software:"📱",security:"🔐",edge:"📡"}};
 
  // ── Wildcard ──────────────────────────────────────────────────────────────
  const wildcard  = RADAR.wildcard || null;
  const wcSection = document.getElementById("wildcard-section");
  const wcCard    = document.getElementById("wildcard-card");
  if (wildcard && wcSection && wcCard) {{
    wcSection.style.display = "block";
    const wret = wildcard.ret_1mo == null ? "—" : wildcard.ret_1mo >= 0 ? `+${{wildcard.ret_1mo}}%` : `${{wildcard.ret_1mo}}%`;
    const wrc  = wildcard.ret_1mo == null ? "#888780" : wildcard.ret_1mo >= 0 ? "#27500A" : "#A32D2D";
    const wlg  = wildcard.latest_growth ? `Rev +${{wildcard.latest_growth?.toFixed(0)}}%` : "";
    const wgm  = wildcard.gross_margin  ? `GM ${{wildcard.gross_margin}}%` : "";
    const wtraj = (wildcard.trajectory || []).join(" ");
    const wPrompt = `Deep dive on ${{wildcard.ticker}} (${{wildcard.name}}) as a potential under-the-radar AI play. Only ${{wildcard.analyst_count}} analysts cover this company. Analyse: revenue acceleration trend, gross margin, competitive moat in the AI value chain, and what specific catalyst could make this the next Nvidia-like breakout.`;
    const wcLayer   = LAYERS.find(x => x.id === wildcard.layer);
    const wcContext = wcLayer ? `the ${{wcLayer.n1}} ${{wcLayer.n2}} layer` : `the ${{wildcard.layer}} layer`;
 
    wcCard.innerHTML = `
      <div style="background:white;border:1px solid #EF9F27;border-radius:10px;overflow:hidden">
        <div style="padding:12px 14px;border-bottom:0.5px solid #E0DFDC;display:flex;justify-content:space-between;align-items:flex-start">
          <div>
            <div style="font-size:20px;font-weight:500;color:#1A1A1A">${{wildcard.ticker}}</div>
            <div style="font-size:11px;color:#888780;margin-top:2px">${{wildcard.name}} · ${{wildcard.layer}}</div>
          </div>
          <div style="display:flex;flex-direction:column;align-items:flex-end;gap:6px">
            <span style="font-size:10px;padding:2px 8px;background:#FFF3CD;color:#856404;border:0.5px solid #EF9F27;border-radius:4px">
              ${{wildcard.analyst_count}} analysts cover it (low coverage)
            </span>
            <button onclick="sendPrompt('${{wPrompt}}')"
                    style="font-size:11px;font-weight:500;padding:6px 14px;border:1px solid #378ADD;border-radius:6px;background:#E6F1FB;color:#0C447C;cursor:pointer">
              🔍 Deep dive ↗
            </button>
          </div>
        </div>
        <div style="display:flex;border-bottom:0.5px solid #E0DFDC">
          <div style="flex:1;padding:8px 12px;border-right:0.5px solid #E0DFDC">
            <div style="font-size:10px;color:#888780;margin-bottom:3px">Revenue</div>
            <div style="font-size:12px;font-weight:500;color:${{wrc}}">${{wlg}}</div>
          </div>
          <div style="flex:1;padding:8px 12px;border-right:0.5px solid #E0DFDC">
            <div style="font-size:10px;color:#888780;margin-bottom:3px">Gross margin</div>
            <div style="font-size:12px;font-weight:500;color:#1A1A1A">${{wgm}}</div>
          </div>
          <div style="flex:1;padding:8px 12px;border-right:0.5px solid #E0DFDC">
            <div style="font-size:10px;color:#888780;margin-bottom:3px">1-month return</div>
            <div style="font-size:12px;font-weight:500;color:${{wrc}}">${{wret}}</div>
          </div>
          <div style="flex:1;padding:8px 12px">
            <div style="font-size:10px;color:#888780;margin-bottom:3px">Momentum</div>
            <div style="font-size:12px;font-weight:500;color:#1A1A1A">${{wtraj}}</div>
          </div>
        </div>
        <div style="padding:10px 14px;background:#F8F8F7">
          <div style="font-size:10px;color:#888780;margin-bottom:6px">6-month price trend</div>
          <div id="wc-chart-wrap" style="position:relative;height:80px">
            <canvas id="wc-spark" style="width:100%;height:100%"></canvas>
          </div>
        </div>
        <div style="padding:10px 14px;font-size:11px;color:#5F5E5A;line-height:1.6;border-top:0.5px solid #E0DFDC">
          ${{wildcard.ticker}} is in ${{wcContext}}. Shown for revenue YoY of ${{wildcard.latest_growth != null ? (wildcard.latest_growth >= 0 ? "+" : "") + wildcard.latest_growth.toFixed(0) + "%" : "(missing)"}}
          with relatively low analyst coverage (${{wildcard.analyst_count}} analysts). This dashboard hasn't tested whether that predicts returns.
        </div>
      </div>`;
 
    // Render wildcard sparkline
    setTimeout(() => {{
      const wcSpark = document.getElementById("wc-spark");
      if (wcSpark && wildcard.sparkline && wildcard.sparkline.length > 3) {{
        const wcData = wildcard.sparkline;
        const wcMn   = Math.min(...wcData);
        const wcMx   = Math.max(...wcData);
        if (wcMx - wcMn > 1) {{
          const wcPad  = (wcMx - wcMn) * 0.12;
          const wcCol  = wildcard.ret_1mo >= 0 ? "#3B6D11" : "#A32D2D";
          const wcBg   = wcCol === "#3B6D11" ? "rgba(39,80,10,0.07)" : "rgba(163,45,45,0.07)";
          const wcToday = new Date();
          const wcLabels = wcData.map((_, i) => {{
            const d = new Date(wcToday);
            d.setDate(d.getDate() - (wcData.length - 1 - i) * 6);
            return d.toLocaleDateString("en", {{month:"short", day:"numeric"}});
          }});
          try {{
            new Chart(wcSpark, {{
              type: "line",
              data: {{ labels: wcLabels, datasets: [{{ data: wcData, borderColor: wcCol,
                       borderWidth: 2, pointRadius: 0, fill: true, backgroundColor: wcBg, tension: 0.4 }}] }},
              options: {{
                responsive: true, maintainAspectRatio: false,
                plugins: {{ legend:{{display:false}}, tooltip:{{ callbacks:{{ label: c => "$" + c.parsed.y.toFixed(0) }} }} }},
                scales: {{
                  x: {{ display:true, ticks:{{maxTicksLimit:5,font:{{size:9}},color:"#888780",maxRotation:0}},
                        grid:{{display:false}}, border:{{display:false}} }},
                  y: {{ display:true, min:wcMn-wcPad, max:wcMx+wcPad,
                        ticks:{{maxTicksLimit:3,font:{{size:9}},color:"#888780",callback:v=>"$"+Math.round(v)}},
                        grid:{{color:"rgba(0,0,0,0.04)"}}, border:{{display:false}} }}
                }},
                animation: {{duration:500}}
              }}
            }});
          }} catch(e) {{ console.log("Wildcard chart error:", e); }}
        }} else {{
          document.getElementById("wc-chart-wrap").innerHTML =
            '<div style="display:flex;align-items:center;justify-content:center;height:100%;font-size:11px;color:#B4B2A9;font-style:italic">Price history loading...</div>';
        }}
      }}
    }}, 150);
  }}
 
  // ── Top 5 grid ────────────────────────────────────────────────────────────
  const um = document.getElementById("radar-unmeasured");
  if (um && RADAR.unmeasured && RADAR.unmeasured.length) {{
    um.textContent = "High growth, acceleration not yet measurable (fewer than 6 quarters): " +
      RADAR.unmeasured.map(u => `${{u.ticker}} ${{u.latest_growth >= 0 ? "+" : ""}}${{u.latest_growth.toFixed(0)}}%`).join(", ");
  }}
  grid.innerHTML = (RADAR.top5 || []).map((r, i) => {{
    const pct    = Math.min(100, r.score);
    const traj   = (r.trajectory || []).join(" ");
    const ret1   = r.ret_1mo == null ? "—" : r.ret_1mo >= 0 ? `+${{r.ret_1mo}}%` : `${{r.ret_1mo}}%`;
    const retCol = r.ret_1mo == null ? "#888780" : r.ret_1mo >= 0 ? "#27500A" : "#A32D2D";
    const gm     = r.gross_margin ? `GM ${{r.gross_margin}}%` : "";
    const lg     = r.latest_growth != null ? `Rev YoY ${{r.latest_growth > 0 ? "+" : ""}}${{r.latest_growth.toFixed(0)}}%${{r.quarter ? " (qtr " + r.quarter + ")" : ""}}` : "";
 
    return `<div class="radar-card">
      <div class="radar-rank">#${{i+1}} ${{LAYER_SHORT[r.layer]||""}} ${{r.layer}}</div>
      <div class="radar-sym">${{r.ticker}}</div>
      <div class="radar-name">${{r.name}}</div>
      <div class="radar-traj">${{traj}}</div>
      <div class="radar-bar-wrap"><div class="radar-bar" style="width:${{pct}}%"></div></div>
      <div class="radar-meta">
        <span>accelerating ${{r.consecutive}} of last ${{r.compared}} quarters · avg ${{fmt(r.trend_delta)}} pp/qtr over ${{r.compared}} quarters</span>
      </div>
      <div class="radar-meta">
        <span style="color:${{retCol}}">${{ret1}} (1mo)</span>
        ${{lg ? `<span>${{lg}}</span>` : ""}}
        ${{gm ? `<span>${{gm}}</span>` : ""}}
      </div>
      <div style="margin-top:4px">
        <button onclick="sendPrompt('Deep dive on ${{r.ticker}} (${{r.name}}) as a potential Next Nvidia play. Analyse their revenue acceleration, gross margin trend, competitive position and what would confirm or invalidate the bull case.')"
                style="font-size:10px;padding:3px 8px;border:0.5px solid #E0DFDC;
                       border-radius:4px;background:white;cursor:pointer;color:#1A1A1A">
          Deep dive ↗
        </button>
      </div>
    </div>`;
  }}).join("");
}}
 
function buildTopTicker(layers) {{
  const el = document.getElementById("top-ticker");
  if (!el) return;
  const STATUS   = {{Red:"Hot",Orange:"Emerging",Green:"Neutral",Blue:"Cooling"}};
  const ICONS    = {{energy:"⚡",compute:"💻",memory:"🧠",infra:"🏗️",cloud:"☁️",software:"📱",security:"🔐"}};
  const items = [];
  layers.forEach(l => {{
    l.tickers.slice(0,3).forEach(t => {{
      const dir = t.ret30 == null ? "neu" : t.ret30 > 1 ? "up" : t.ret30 < -1 ? "dn" : "neu";
      items.push(`<span class="t-item">
        <span class="t-sym">${{t.sym}}</span>
        <span>${{ICONS[l.id]||""}} ${{l.n1}} · ${{STATUS[l.color]||"Neutral"}}</span>
        <span class="t-${{dir}}">${{t.ret30 == null ? "—" : (t.ret30>=0?"+":"") + t.ret30.toFixed(1) + "%"}}</span>
      </span>`);
    }});
  }});
  el.innerHTML = [...items,...items].join("");
}}
 
function buildSignalBars() {{
  const wrap = document.getElementById("signal-bars");
  if (!wrap) return;
  const heights = [8,14,22,28,24,18,10,14,20,28,22,16,8,12,20,26,28,18,10,8];
  const colors  = ["#378ADD","#378ADD","#534AB7","#534AB7","#E24B4A","#E24B4A",
                   "#534AB7","#534AB7","#378ADD","#378ADD","#534AB7","#E24B4A",
                   "#E24B4A","#534AB7","#378ADD","#378ADD","#534AB7","#534AB7","#E24B4A","#378ADD"];
  wrap.innerHTML = heights.map((h,i) =>
    `<div class="sbar" style="height:${{h}}px;background:${{colors[i]}};animation-delay:${{(i*0.07).toFixed(2)}}s"></div>`
  ).join("");
}}
 
function buildTrackRecord() {{
  const section = document.getElementById("track-record");
  const rows    = document.getElementById("track-rows");
  const cur = (TRACK_RECORD && TRACK_RECORD.current) || [], old = (TRACK_RECORD && TRACK_RECORD.old) || [];
  if (!cur.length && !old.length) return;
  section.style.display = "block";
  const d = iso => {{ const [y, m, dd] = iso.split("-").map(Number); return new Date(Date.UTC(y, m - 1, dd)).toLocaleDateString("en", {{month: "short", day: "numeric", timeZone: "UTC"}}); }};
  const pct = v => v == null ? "—" : `${{v >= 0 ? "+" : ""}}${{v.toFixed(1)}}%`;
  const row = r => {{
    const col = r.ret_pct == null ? "#888780" : r.ret_pct > 0 ? "#27500A" : r.ret_pct < 0 ? "#A32D2D" : "#888780";
    return `<div style="display:flex;justify-content:space-between;align-items:center;
                         padding:6px 0;border-bottom:0.5px solid #E0DFDC;font-size:11px">
      <div>
        <span style="font-weight:500;color:#1A1A1A">${{r.ticker}}</span>
        <span style="color:#888780;margin-left:8px">${{d(r.first)}} → ${{r.active ? "now" : d(r.end)}}${{r.entry != null ? " · entry $" + r.entry.toLocaleString() : ""}}</span>
      </div>
      <span><span style="font-weight:500;color:${{col}}">${{pct(r.ret_pct)}}</span>
            <span style="color:#888780;margin-left:6px">NASDAQ ${{pct(r.nasdaq_pct)}}</span></span>
    </div>`;
  }};
  rows.innerHTML = cur.map(row).join("") + (old.length
    ? `<div style="font-size:10px;font-weight:500;color:#888780;margin:10px 0 2px">Old method (before Oct 24) — entry reconstructed from historical close; these picks were published with Buy/Watch/Avoid wording</div>` + old.map(row).join("")
      + `<div style="font-size:10px;color:#B4B2A9;margin-top:4px">AVGO was shown on the evening of Sep 29 and replaced before the next open.</div>`
    : "");
}}

function toggleMeth() {{
  const b = document.getElementById("meth-body");
  const a = document.getElementById("marrow");
  const open = b.classList.toggle("open");
  a.textContent = open ? "▴" : "▾";
}}
 
function sendPrompt(text) {{
  window.open('https://claude.ai/new?q=' + encodeURIComponent(text), '_blank');
}}
 
showStaleBanner();
buildChain(); buildExpand(); buildHeat(); buildAnalysis();
 
function buildHeroStatus() {{
  const el = document.getElementById("hero-chain-status");
  if (!el || !LAYERS.length) return;
  const HCOLOR = {{
    Red:    {{label:"BOTTLENECK", val:"#E24B4A", bg:"rgba(226,75,74,0.12)",   border:"rgba(226,75,74,0.5)"}},
    Orange: {{label:"EMERGING",   val:"#EF9F27", bg:"rgba(239,159,39,0.10)",  border:"rgba(239,159,39,0.4)"}},
    Green:  {{label:"NEUTRAL",    val:"#639922", bg:"rgba(8,8,26,0.5)",        border:"rgba(255,255,255,0.04)"}},
    Blue:   {{label:"EASING",     val:"#378ADD", bg:"rgba(55,138,221,0.10)",  border:"rgba(55,138,221,0.3)"}},
  }};
  const order = {{Red:0, Orange:1, Blue:2, Green:3}};
  const sorted = [...LAYERS].sort((a,b) => (order[a.color] ?? 3) - (order[b.color] ?? 3));
  el.innerHTML = sorted.map(l => {{
    const c = HCOLOR[l.color] || HCOLOR.Green;
    return `<div style="flex:1;padding:7px 10px;background:${{c.bg}};border-right:0.5px solid rgba(255,255,255,0.06);">
      <div style="font-size:8px;color:${{c.val}};font-weight:600;letter-spacing:.08em;margin-bottom:1px">${{c.label}}</div>
      <div style="font-size:11px;font-weight:500;color:#fff;margin-bottom:1px">${{l.n1}}</div>
      <div style="font-size:16px;font-weight:500;color:${{c.val}};line-height:1">${{l.score.toFixed(0)}}</div>
    </div>`;
  }}).join("");
}}
buildHeroStatus();
buildRadar(); buildTopTicker(LAYERS); buildSignalBars(); buildTrackRecord();
document.getElementById("chain").addEventListener("scroll", updateChainFade, {{passive:true}});
window.addEventListener("resize", updateChainFade);
</script>
</body>
</html>"""
 
    path = Path("index.html")
    path.write_text(html, encoding="utf-8")
    log.info(f"  Dashboard saved: {path.absolute()}")
    return str(path.absolute())
 
 
# ── Delivery ──────────────────────────────────────────────────────────────────
 
def deliver(analysis: str, html_path: str):
    method = DELIVERY_METHOD.lower()
    if method == "email":
        _send_email(analysis, html_path)
    elif method == "telegram":
        _send_telegram(analysis)
    else:
        _print_console(analysis, html_path)
 
 
def _print_console(analysis: str, html_path: str):
    print("\n" + "="*60)
    print("  DAILY AI INVESTMENT REPORT")
    print("="*60)
    print(analysis)
    print("="*60)
    print(f"\nDashboard: {html_path}")
    print("Open this file in your browser.\n")
 
 
def _send_email(analysis: str, html_path: str):
    try:
        date_str = datetime.datetime.now().strftime("%b %d, %Y")
        msg = MIMEMultipart("alternative")
        msg["Subject"] = f"AI Investment Report — {date_str}"
        msg["From"]    = EMAIL_SENDER
        msg["To"]      = EMAIL_RECIPIENT
        html_body = Path(html_path).read_text(encoding="utf-8") if Path(html_path).exists() else analysis
        msg.attach(MIMEText(analysis, "plain"))
        msg.attach(MIMEText(html_body, "html"))
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as s:
            s.starttls()
            s.login(EMAIL_SENDER, EMAIL_PASSWORD)
            s.sendmail(EMAIL_SENDER, EMAIL_RECIPIENT, msg.as_string())
        log.info(f"  Email sent to {EMAIL_RECIPIENT}")
    except Exception as e:
        log.error(f"  Email failed: {e}")
        _print_console(analysis, html_path)
 
 
def _send_telegram(analysis: str):
    try:
        import requests
        url    = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
        chunks = [analysis[i:i+4000] for i in range(0, len(analysis), 4000)]
        for chunk in chunks:
            requests.post(url, json={{
                "chat_id": TELEGRAM_CHAT_ID,
                "text": chunk, "parse_mode": "Markdown"
            }}, timeout=15).raise_for_status()
        log.info("  Telegram sent")
    except Exception as e:
        log.error(f"  Telegram failed: {e}")
        _print_console(analysis, "")