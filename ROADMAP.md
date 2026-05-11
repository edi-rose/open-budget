# Roadmap — Personal Finance Dashboard

A phased path forward, organised as **Now / Next / Later**. Items in **Now** are low-risk and high-payoff. **Next** is the meatier work that's worth doing once the foundation is tidy. **Later** is "if we ever want a real dashboard."

Companion document: [`REVIEW.md`](./REVIEW.md) for the why behind these items.

---

## Now — housekeeping (a weekend's worth)

### 1. Documentation refresh
- Make the README match reality (covered separately — already done in this review pass).
- Remove the dangling `REBUILD_PLAN.md` and `legacy/` references, and drop the corresponding `exclude` line in `pyproject.toml`.
- Add a one-paragraph "architecture at a glance" block to the README so a new reader can place each module.

### 2. Dead-code purge
- Delete `cli._stub`.
- Drop the unused `from collections import defaultdict` import inside `cmd_spend_cat`.
- Simplify `cmd_review`'s tautological return.
- Decide on the fate of `budget.cycle_period_progress` (the hardcoded-20th version) — keep as a documented fallback, or delete now that `cycle_period_progress_from_dates` exists.

### 3. Akahu client hardening
- Cap pagination at, say, 500 pages and raise if exceeded.
- Respect `Retry-After` on 429s and treat them as retryable.
- Add `responses`- or `requests-mock`-backed unit tests covering retry, 4xx, and pagination.

### 4. Fill the test holes
- Add tests for `assign_pay_cycles_from_salary` (single salary, multiple salaries, no salary fallback).
- Add `apply_rules` × `akahu_map` tests: hit, ignore, and miss.
- Add one end-to-end CLI smoke test per command via `subprocess.run([sys.executable, "-m", "finance", ...])` against the fixtures.

### 5. First-run friendliness
- When `finance accounts` runs and every account is unmapped, escalate the warning to a 2-line "do this next" block. The mapping step is the most common stumbling point and currently surfaces only as a yellow warning.

---

## Next — structural work (a few evenings)

### 6. Split `cli.py`
- `finance/cli/__init__.py` → `build_parser` and `main`.
- `finance/cli/spend.py`, `finance/cli/budget.py`, `finance/cli/investments.py`, `finance/cli/net_worth.py`, `finance/cli/sync.py`, etc.
- Side benefit: rendering helpers per command can shrink to ~40 lines each.

### 7. Lift business logic out of CLI commands
- The "ledger vs snapshot anchor" basis-selection inside `cmd_investments` belongs in `net_worth.py` (or a new `investments.py`). Once it's a pure function it's testable.
- Per-period rollup composition (`_render_period`) could move to `spending.py` and return a dict the CLI just renders.

### 8. Output modes
- Add a top-level `--format {table,json,csv}` flag (default `table`).
- Pipe-friendly JSON output unlocks downstream automation (dashboards, AI summaries, scheduled reports).
- Add `--quiet` to suppress section headers and `--no-color` for redirection-safe output.

### 9. Type-checking + lint
- Adopt `ruff` for lint + format. Most of the code is already clean enough that a `ruff check` will be near-empty.
- Adopt `mypy --strict` opt-in module-by-module, starting with `transform.py`, `spending.py`, `budget.py`. The pure-function modules will pass with very few annotations changes.
- Add a tiny `make test lint typecheck` Makefile (or `nox`/`uv`).

### 10. CI
- A single GitHub Actions / Forgejo / whatever-you-use workflow that runs `pytest`, `ruff`, and `mypy` on push. ~30 lines of YAML. Catches drift without ceremony.

### 11. Multi-owner support
- Make `OWNER_DEFAULT` configurable via env var (`FINANCE_DEFAULT_OWNER`) rather than hardcoded.
- Owner-aware salary inference in `assign_pay_cycles_from_salary` — group by owner and compute cycles independently when each person has their own pay rhythm.
- Per-owner budgets (key like `"Groceries:edi": 200, "Groceries:tyla": 200` or a nested object).

### 12. Schema versioning
- Stamp each generated JSON with `"_schema": 1` and check it on load. Adds a paper trail when shapes evolve and makes migrations less scary.

---

## Later — the actual dashboard (a few weekends)

### 13. Single-file HTML report
- A `finance report` command that produces a self-contained `report.html` (or `report.pdf`) with the current month's headlines, top categories, budget bars, and a 6-cycle trend chart. No server needed; you open it in a browser.
- Easiest path: render `finance/templates/report.html.j2` with Jinja2 + inline Chart.js / sparkline SVGs. Adds one dep.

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

## A suggested order of operations

1. Documentation refresh + dead-code purge + first-run warning (1–2 hours). Ship.
2. Akahu hardening + missing tests (an evening).
3. Split `cli.py` and lift `cmd_investments` logic into `net_worth.py` (an evening, plus tests).
4. `--format json` + CI + ruff (an evening). This unlocks everything in **Later**.
5. Pick **one** Later item to give the repo its name back — I'd start with the single-file HTML report, because it's the smallest piece of work that gives the user a "dashboard" in the literal sense.

Each of the above is independent — none of them block the others, so you can skip around based on what's most fun on a given week.
