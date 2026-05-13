# Roadmap — Personal Finance Dashboard

A phased path forward, organised as **Now / Next / Later**. Items in **Now** are low-risk and high-payoff. **Next** is the meatier work that's worth doing once the foundation is tidy. **Later** is "if we ever want a real dashboard."

Companion document: [`REVIEW.md`](./REVIEW.md) for the why behind these items.

> **Current position (May 2026):** All of Now and Next are shipped. Items 13 (HTML report) and 14 (debt tracking) are done. We're into Later — next candidates are item 15 (scheduled sync) or item 16 (AI insights).

---

## Now — housekeeping ✅

### 1. Documentation refresh ✅
- README matches reality — architecture diagram updated for `cli/` package and `report_html.py`.
- `REBUILD_PLAN.md` and `legacy/` references removed. `exclude` in `pyproject.toml` cleaned up.
- "Architecture at a glance" block in README.

### 2. Dead-code purge ✅
- `cli._stub` deleted.
- Unused `defaultdict` imports removed.
- `cmd_review`'s tautological return cleaned up.
- `budget.cycle_period_progress` kept as a documented fallback (the `_from_dates` version is preferred when real salary data exists).
- Old monolithic `finance/cli.py` replaced with a 5-line deprecation comment. _(Run `git rm finance/cli.py` to finish the job.)_

### 3. Akahu client hardening ✅
- Pagination capped at `_MAX_PAGES = 500`; raises if exceeded.
- `Retry-After` header respected on 429s; treated as retryable.
- Unit tests added for retry, 4xx, and pagination.

### 4. Fill the test holes ✅
- `test_pay_cycles.py`: single salary, multiple salaries, no-salary fallback.
- `test_categorise.py`: `apply_rules` × `akahu_map` — hit, ignore, miss.
- `test_cli_smoke.py`: end-to-end subprocess smoke test for every offline command.
- Total: **153 unit tests**, all green, ~5 s.

### 5. First-run friendliness ✅
- When `finance accounts` finds every account unmapped, warning escalated to a 2-line "do this next" block.

---

## Next — structural work ✅

### 6. Split `cli.py` ✅
- `finance/cli/__init__.py` — `build_parser` and `main`.
- `finance/cli/spend.py`, `budget.py`, `investments.py`, `net_worth.py`, `sync.py`, `categorise.py`, `export.py`, `report.py`.
- Rendering helpers per command are ~40–80 lines each.

### 7. Lift business logic out of CLI commands ✅
- `cmd_investments` basis-selection moved into `net_worth.py`.
- `_render_period` composition moved to `spending.py` as `period_summary`.

### 8. Output modes ✅
- Global `--format {table,json,csv}` flag (default `table`).
- `--quiet` suppresses section headers.
- `--no-color` for redirection-safe output.

### 9. Type-checking + lint ✅
- `ruff` adopted for lint + format. Passes clean.
- `mypy --strict` enabled opt-in on `transform.py`, `spending.py`, `budget.py`. Configured in `[tool.mypy]` with a `files = [...]` list — extend module-by-module as annotations improve.
- CI runs `ruff check` + `mypy` + `pytest` on every push.

### 10. CI ✅
- `.github/workflows/ci.yml` — `pytest`, `ruff`, `mypy` on Python 3.10 and 3.12 on push/PR.

### 11. Multi-owner support ✅
- `OWNER_DEFAULT` configurable via `FINANCE_DEFAULT_OWNER` env var.
- `assign_pay_cycles_from_salary` groups by owner and computes cycles independently.
- Per-owner budgets via `"Groceries:edi": 200` keys in `budgets.json`; `budgets_for_owner` resolves them.

### 12. Schema versioning ✅
- Every generated JSON stamped with `"_schema": 1`.
- `store.py` checks on load; warns for unversioned legacy files and continues.

---

## Later — the actual dashboard

### 13. Single-file HTML report ✅
- `finance report` produces a self-contained `report.html` and opens it in the browser.
- Contains: four headline cards (spent / income / net / cycle progress), budget progress bars (colour-coded vs time-elapsed), top-category breakdown, 6-cycle trend line chart (Chart.js from CDN).
- Flags: `--cycle YYYY-MM`, `--month YYYY-MM`, `--output FILE`, `--no-open`.
- Pure `report_html.py` module (data → HTML string) is tested independently of the CLI.

### 14. Interactive web view
- Streamlit or FastAPI + Vue. Streamlit will be faster to ship; FastAPI will scale better if you ever want a hosted version.
- Reuses the same JSON files on disk — no DB introduction needed at this stage.

### 15. Scheduled sync
- A small "run once a day" loop that calls `finance sync && finance categorize` and posts a Slack/email summary if budget is tracking over.
- The existing JSON layout makes this almost trivial; the only real work is choosing where the scheduler lives.

### 16. AI-assisted insights
- Beyond merchant categorisation, extend the AI integration to produce a short weekly digest ("you spent 28% more on Eating Out vs your cycle baseline; one outlier was X"). Cheap with Haiku; just a structured prompt around the existing JSON.
- Make insights opt-in and cacheable so reruns are free.

### 17. Forecasting + simulations
- Project end-of-cycle spend by category from current run-rate × days remaining.
- "What if I cut Eating Out by 30% for 3 cycles?" — straightforward arithmetic over the historical JSON, easy to expose as a `finance forecast` subcommand.

### 18. Investments deepening
- Time-weighted return per investment account, not just absolute gain since first snapshot.
- Per-holding cost basis from contribution history (when Akahu exposes it).
- Distinguish realised vs unrealised P&L for Sharesies/Hatch.

---

## Suggested order of operations

1. ~~Documentation refresh + dead-code purge + first-run warning.~~ ✅
2. ~~Akahu hardening + missing tests.~~ ✅
3. ~~Split `cli.py` and lift `cmd_investments` logic into `net_worth.py`.~~ ✅
4. ~~`--format json` + CI + ruff.~~ ✅ _(mypy added too)_
5. ~~Single-file HTML report.~~ ✅
6. **Next:** scheduled sync (15) is the smallest delta; AI insights (16) reuses infrastructure already in place and is the highest-leverage pick.
