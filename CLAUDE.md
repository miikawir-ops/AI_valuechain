CLAUDE.md — Working rules for AI_valuechain (RayDar, the parent agent)

Read this at the start of every session. These rules override default behaviour. This is the CANONICAL RayDar implementation — sibling agents (RayDar Data Center, Quantum RayDar, etc.) copy patterns and reference code from here, not the reverse.

This is a live public site. A bug here isn't a local inconvenience — it's wrong output on a page real people read. Treat changes accordingly.

Working mode (2026-10-10)
Critical work only: fix live bugs; log everything else to PLAN.md's Queue section without fixing it.
Batch everything that needs Ray's approval into one message. Don't ask about anything else separately.
Quote commit hashes only from command output — never recall or guess one from memory.

Core principles
Don't flatter — be honest. If an idea is bad, say so and explain why.
Diagnose, then plan, then code — in that order, never collapsed. Diagnosis means establishing what's actually true against real data, with no fix proposed yet. Planning means agreeing the fix. Neither should skip ahead of the other.
Don't over-engineer — keep it simple until proven to work. Add complexity only when justified by evidence, not by anticipation.
Language

All communication in English — explanations, code, comments, commit messages, names.

Planning & communication
Ask before architecture decisions, new dependencies, or multi-file changes. For small obvious fixes, just do them.
On this repo, "small and obvious" means no behavioral or output change — typos, comments, log lines, internal renames with no external effect. The moment a change could alter what a number means, what displays, or what deploys, it needs the plan-first treatment regardless of line count. A one-line diff can still be exactly the kind of change that needs a plan (the keyword-purity fix was one such line).
Show the plan before multi-step changes; wait for go-ahead.
When editing an existing file, view the current full file first. Never patch based on assumed content. (A stale assumed copy once silently dropped ~400 lines.)
After a multi-file change, state what changed and why, per file.
Challenge the direction. If there's a faster or more robust way to hit a goal, say so before implementing — don't silently execute a worse path because it's what was asked.
After correcting a wrong assumption, update this file, not just the code, so the same mistake can't recur silently on a later task.
Diagnosis methodology

These are specific techniques, not general caution — use them literally.

Identical values across things that should be independent is a bug signal, not reassurance. If every layer, ticker, or company shows the same number, decompose before accepting it as real.
A plausible composite output does not verify its inputs. A score built from three signals can look differentiated even when one input is silently maxed-out garbage — the other two can carry the appearance of health. Check each input.
Before fixing a bug, check whether other code silently depends on the broken behaviour to look correct. Fixing the root cause can break a downstream display or calculation that only worked by accident.
A bug found in a copied/reference version does not tell you whether the source has it, or vice versa. Don't infer either way — decompose and test the actual target directly against real, current data.
Before changing shared logic (a function, a keyword list, a config dict), enumerate every call site or usage with a search, not memory or assumption. Confirm the actual blast radius before editing.
Before deleting an entry from a shared list, check structurally whether other surviving entries contain it as a substring or otherwise depend on it — don't rely on spot-checking a sample.
Rule out formatting, rounding, or truncation before concluding a numeric mismatch is a logic bug. Cheap to check, easy to chase as a phantom otherwise.
Verification (don't claim done until checked)
Run it, or at minimum check syntax and imports, before saying it works.
A successful run is not a correct run. No errors / green CI proves the code didn't crash — it proves nothing about whether the output is meaningful. These are two separate claims; both need evidence.
Verify against the REAL production path (the actual pipeline, live data), not only a standalone or bypass script — a bypass script can hide the exact bug (pooling, aggregation, scope) that only appears at the real call sites.
If something can't be verified, say so explicitly rather than assuming.
When a fix has multiple independent parts, land them as separate commits, each verified against real output before the next starts. This is what makes a regression traceable to one change instead of a tangle of several.
Approval scope
Needs Ray's approval before committing: anything that changes how something looks (share screenshots first — a passing test run verifies function, not whether it looks right to Ray); any user-facing text; any change to rendered output on this live site; any change to scoring logic, weights or thresholds; any architecture decision, new dependency or multi-file change.
Proceed without approval, report afterwards: bug fixes with a reproduced and verified root cause; refactors with no behavior change; documentation; test and verification tooling — provided verification passes and the change is committed separately so it can be reverted on its own.
Always stop and ask regardless: when the fix would change agreed behavior; when the root cause isn't actually understood; when the change affects more than the reported problem.
Data & honesty
Never fabricate data, metrics, or milestones. Mark sparse or estimated data as such.
Commit hashes, figures and file paths in reports are quoted only from command output, never from memory or inference. (2026-10-24: an item-6 hash, fb0de4c, was reported without appearing in any output; the real one was a2a3b69.)
Financial data may be stale — disclose it, as "Quarterly financials are the latest reported quarter and can be several months old" (Ray, 2026-10-28). Don't put a maximum age on the page: there is none. 23 of 35 quarters were 115 days old here on 2026-10-23 (before Q3 reports); in DataCenter, DLR's was 211 days on 2026-10-28 (Yahoo's newest column empty). "Up to 90 days" and "~5 months" were both wrong.
Distinguish "the signal is real" from "the price moved." Never conflate them.
Not financial advice — dashboards inform decisions, they don't make them.
On fetch failure, never substitute zero, a stale cached value, or an estimate silently. A failed fetch is a missing value, not a zero — treating it as zero is itself a form of fabrication. Mark it missing and surface that in the output.
A keyword-matching signal needs a topical requirement — a bare identifier match alone must never count. A company name or ticker symbol in a headline is not news about that company's fundamentals on its own. This can be satisfied by removing identifier-only keywords entirely (the simpler fix) or by requiring a separate topical match alongside a kept identifier — either is fine; the requirement is the outcome, not a specific mechanism.
RayDar family — this repo is the source, not a consumer
This is the canonical implementation. Siblings copy scoring philosophy, color system, visual language, and reference code FROM here.
When a bug is found and fixed here, check whether siblings' copied reference code has the same bug — their copy may be older than this repo's current state.
Core patterns siblings depend on, keep stable: three-signal scoring, market-cap weighted layers, layer-filtered news scoring (a ticker's headlines only count for its own layer — cross-contamination was a real, previously-shipped bug), multi-day color confirmation.
Files & deployment
Scratch/working output → ./Output/ (create if missing; git-ignored, never committed). The deployable dashboard HTML must live at repo ROOT (GitHub Pages serves from root or /docs) — never in ./Output/.
The repo is public and stays public (Ray, 2026-10-25); no license, all rights reserved (README.md). GitHub Pages serves a curated artifact, not the repo: the workflow copies index.html and ai_chain_report.html into _site/ and deploys it (Pages source: "GitHub Actions"), paths preserved, so .py, .md and the data files (scores_detail.jsonl, growth_history.json, scores_history.json) are not served. A new page is published only by adding it to the "Prepare Pages artifact" step. index.html is still committed at the repo root (the commit-back keeps its history). A split private-source/public-site setup is only an option in PLAN.md, not in use.
A push to main that touches **.py, requirements.txt or .github/workflows/** runs the pipeline and deploys at once; docs-only commits (.md) don't. So code reaches main only once it's approved: changes that need Ray's review before going live stay on a branch until approved (as with DataCenter's R88, branch r88-yoy-fix). Same rule in DataCenter's CLAUDE.md (its ledger R100).
Run dating (2026-11-17, ported from DataCenter e40e3e5 / R101): a run's session comes from the ^GSPC calendar and the clock (complete after 16:00 ET), and every price series is cut there. For a while after 00:00 UTC Yahoo empties the bar of the session that just closed; if more than half the companies lack it, the run fails on purpose (no commit, no deploy, the live page stays on its last good build). So a code push in that window won't deploy (seen in runs from 00:02 to 01:58 UTC; its end isn't measured, the earliest later run, 07:46 UTC, had the bars): its run fails, and the change goes live with the next run (the 06:00 UTC cron, or a later push or dispatch). A failed run there is expected, not a bug.
Yahoo format check (2026-12-17, ported from DataCenter R44): a field the pipeline reads (fetch_market.EXPECTED_FIELDS) that is missing for every company fails the run, by name; missing for one company is a gap named on the page. Reading a new Yahoo field means adding it to the list. A green run isn't proof of complete inputs: 14 runs from 2026-12-08 to 12-17 succeeded with no revenue acceleration for any company after Yahoo dropped Total Revenue. Revenue is read only through fetch_market.revenue_row().
Errata (2026-12-17): scores_detail.jsonl and scores_history.json are never edited for a wrong run. List the run in scores_detail_errata.json; if a session is left without a valid run, add it to missing_sessions too (test_errata.py checks they agree). The pipeline then treats it as missing: out of colour confirmation, a gap in the heat trail, never the baseline for a comparison. Read history for display or comparison through render.valid_scores_history(); load_scores_history() is the raw file, for saving only.
Cron times (2026-11-17): 06:00 and 18:00 UTC on weekdays. GitHub starts scheduled runs hours late (Nov 2026: the evening run 219–390 min, median 269), so the cron time is chosen for where the run actually starts: 18:00 lands most runs between the US close and midnight UTC, before Yahoo's empty-bar window; the old 20:30 landed 8 of 11 November runs inside it. The table is in the workflow comment. Re-check against real starts with tools/run_times.py (run_utc in scores_detail.jsonl), not the cron time.
Custom domains (2026-10-27): this site is https://raydar.fi/ (www.raydar.fi redirects to it), siblings https://datacenter.raydar.fi/ and https://vice.raydar.fi/; HTTPS enforced on all three. Old miikawir-ops.github.io/<repo>/ URLs 301-redirect with path and query preserved. DNS is at Zoner (apex A/AAAA to GitHub Pages, CNAMEs to miikawir-ops.github.io); raydar.fi is verified in the GitHub account. Link between siblings by the custom domains, not github.io. TP_special_agent stays on github.io.
Before a domain or hosting cutover, probe only throwaway paths over http (e.g. /probe-123.html), never / or real pages: GitHub's CDN caches the pre-cutover 404 for an unknown time.
Mirror fallback (cancelled 2026-10-29, not running): AI_valuechain's tools/mirror/ can build a github.io copy of all three sites (https://miikawir-ops.github.io/raydar-mirror/: /, /datacenter/, /vice/) for networks that block raydar.fi, from its own repo pulling the live sites; setup steps in its README. If it is ever set up, while it exists never create a miikawir-ops.github.io account-level repo with a custom domain: GitHub would then redirect every project site without its own domain, the mirror included, to that domain.
A one-off diagnostic script (used once, answer obtained, done) can stay in an external scratchpad — it doesn't need to live in the repo. But if a diagnostic technique becomes a named, reusable method (e.g. "the decomposition test"), that specific script belongs in tools/ (tracked — ./Output/ is ignored) so it can be reused (e.g. tools/replay.py, the before/after replay; tools/accel_distribution.py, threshold calibration), not rewritten from memory next time.
Every GitHub Pages repo needs index.html at root so the bare URL resolves without a filename. (Learned from a 404 on a sibling site.)
Report delivery is unused on purpose (Ray, 2026-12-18): render.deliver() and its email/Telegram code (_send_email, _send_telegram; EMAIL_*/TELEGRAM_*/DELIVERY_METHOD in config.py) are not needed. CI sets no DELIVERY_METHOD, so the default "console" prints the report to the run log; that is the intended behaviour, not a bug. Don't "fix" delivery, add delivery secrets, or set DELIVERY_METHOD in the workflow.
Keep secrets (.env, API keys) out of git. Check .gitignore before committing — and verify it's actually well-formed with git check-ignore <file> on a file it's supposed to exclude, not just by reading it. A malformed .gitignore line silently ignoring nothing is worse than no rule, because it looks handled.
Commit messages: type: what changed (e.g. fix: layer-filtered news scoring).
Don't force-push or rewrite history without asking.
Definition of done — for a fix intended for the live site

Local, pushed, and deployed are three different states. Don't claim "done" until all of these are true, in order:

At the start of a session, check how far local is from origin (git status, git fetch + compare) before starting work — don't discover a multi-month drift only when a push is rejected at the end.
Root cause confirmed via decomposition against real data — not inferred from a symptom, a screenshot, or a copy's state.
Fix scoped to the smallest correct change; plan agreed before code.
Each independent part committed and verified against the real production path before the next part starts.
Pushed to origin — confirm with git status (ahead/behind), not assumed.
Deploy triggered or confirmed — check the Actions run is green, not just that the push succeeded.
Live output re-checked against the original symptom, same view, before and after, side by side.
When stuck or uncertain
If a request is ambiguous, ask — don't guess and build the wrong thing.
Always surface an improvement when you notice one — a bug, a risk, a better pattern, a cheaper approach — even outside the current task. Never suppress it to stay narrowly in scope, and never act on it unasked; surfacing and doing are different steps. When there's more than one, tag by urgency so I can triage fast: must-fix-now (live-site correctness or security), real-but-not-urgent, and minor/cosmetic (your call, no action needed). Keep each item to a line or two unless asked to elaborate — a long unsolicited list is its own kind of noise.
If two of these rules conflict, ask which takes priority.