# Code Review — Personal Finance Dashboard

_Review date: 2026-05-10. Reviewed against the repo at HEAD, commit-by-eye._

## TL;DR

A well-factored single-user Python CLI that has clearly outgrown its README. The architecture (pure-function core, I/O at the edges, JSON-on-disk store, regex-based categorisation with priority rules) is good and holds up well at ~2,300 lines of source plus ~1,100 lines of tests. All 101 unit tests pass. The biggest issues are documentation drift, a 1,200-line `cli.py` carrying business logic that should live in domain modules, and a couple of small correctness foot-guns around pay-cycle inference and pagination.

Nothing is on fire. Most of the work below is opportunistic cleanup that compounds nicely.

## What's working well

- **Layering is clean.** `transform.py`, `spending.py`, `budget.py`, `categorise.py`, and `net_worth.py` are pure functions over plain dicts. `store.py`, `akahu.py`, and `ai.py` hold all the I/O. The CLI is a thin shim. This is exactly the split the original design called for and it's been kept honest.
- **JSON-on-disk is paying off.** Every artefact is hand-readable, diffs cleanly, and is trivially loaded in tests. Stable sort orders (`(date, id)` for transactions, `(owner, display_name)` for accounts) keep diffs small.
- **Failure modes are loud and early.** Missing env vars, malformed JSON, invalid regex in rules, and unknown categories all raise on load rather than mid-pipeline. `validate_rules` even gives the user a pre-flight check (`finance validate`).
- **Tests are broad and fast.** 101 tests run in <1s. Coverage hits the parts of the system that are genuinely hard to get right: pay-cycle math, rule priority, owner filters, net-worth aggregation, period-progress math (including leap-year February and the December→January cycle wrap), and the regex-escaping helper.
- **Akahu client is sensible.** Retries on 5xx with exponential backoff, never retries 4xx, uses a session for connection reuse, raises a typed `AkahuError`.
- **The AI integration is unobtrusive.** Optional, lazy-loaded, no SDK dependency, fails open (manual mode) when the API key is missing or the call errors. Cost-per-merchant is documented in `.env.example`.
- **Salary-driven pay cycles.** `assign_pay_cycles_from_salary` replaces a hardcoded 20th-of-month rule with whatever date salary actually lands. Nice touch; it's the kind of detail that quietly stops a category of "why is this in the wrong cycle?" bugs.

## Documentation issues

These are the things most likely to confuse a new reader (or future-you).

- **README references files that don't exist.** `REBUILD_PLAN.md` and the `legacy/` folder are both linked from the README but are not in the repo. `pyproject.toml` also has a stale `exclude = ["legacy*", ...]` for a directory that no longer exists.
- **The test count is stale.** README says "45 unit tests across `transform`, `categorise`, `spending`, `budget`." The actual count is 101 across those plus `review` and `net_worth`.
- **CLI surface is under-documented.** The README lists `sync / accounts / categorize / spend / budget` but the CLI also implements `review`, `investments`, `net-worth` (with `snapshot` and `trend`), `export`, and `validate`. The Quick start doesn't mention any of them; the CLI reference table is missing them too.
- **Status line is stale.** "v3 Phase 1 (spending) implemented" — Phase 2/3 features (net worth, investments, manual balances, contribution ledger) are clearly in the codebase already.
- **The pay-cycle convention isn't documented end-to-end.** The README says "20th–19th" but `assign_pay_cycles_from_salary` overrides that with the actual salary date and `pay_cycle_bounds` derives bounds from real salary transactions, falling back to the 20th formula only when no salary data exists. Worth one sentence.
- **`.env.example`** has `ANTHROPIC_MODEL` commented out — fine — but the default in code is `claude-haiku-4-5`. If that model is ever renamed, the only place reflecting the truth is `finance/ai.py:38`. Worth a note that the variable is optional and the default lives in source.
- **No architecture diagram or module map.** With ~13 modules it would help to have a short "what's in each file" section.

## Structural findings

- **`cli.py` is doing too much.** At 1,217 lines it's >5× any other module. About a third of that is argparse wiring (fine) but the rest is real logic — `cmd_investments` alone is ~230 lines and contains the basis-selection heuristic for contributions (ledger vs. snapshot anchor). That logic is untestable through pytest without spinning up the CLI. Recommendation: move `cmd_investments`'s computation into `net_worth.py` (or a new `investments.py`), leave the rendering in `cli.py`.
- **Spend/cycle helpers live across two modules.** `finance.config.to_pay_cycle/current_pay_cycle` exists, but `finance.spending.current_pay_cycle_from_data/pay_cycle_bounds` is the canonical data-driven version. `finance.budget.cycle_period_progress` uses the hardcoded 20th formula and is now superseded by `cycle_period_progress_from_dates`. Both forms are still exported and tested, but the older one is now only a fallback. Worth either deleting the dated form or clearly marking it `_legacy`.
- **Unused / dead code.**
  - `cli._stub` is defined but never called.
  - `cmd_spend_cat` imports `from collections import defaultdict` at the top of the function and never uses it (line 362).
  - `cmd_review` returns `0 if rules_added >= 0 else 1` but `run_interactive` always returns ≥ 0 — the conditional collapses to `return 0`.
- **Imports inside functions.** Many commands lazy-import their dependencies (`from .akahu import AkahuClient` inside `cmd_sync`, etc.). This was probably done for startup speed, but it makes the dependency graph hard to read and tools like `ruff` can't see them as module imports. Consider moving them to file scope unless there's a measurable cold-start cost.
- **Two file handles in `cmd_export`.** `dest = open(args.out, ...) if args.out else sys.stdout` then `try/finally` to conditionally close. A small `contextlib.ExitStack` or splitting into two branches would be cleaner.

## Correctness foot-guns

- **`_paginate` has no page cap.** If Akahu were to return a `cursor.next` forever, the loop runs forever. Add a safety max (e.g. 500 pages) and log/raise if hit.
- **No `Retry-After` handling.** A 429 currently isn't retried (it's neither 5xx nor 4xx in the retry branch — actually it's 4xx so it raises immediately). For personal use it's unlikely to bite, but if you ever back-fill aggressively this is worth a couple of lines.
- **`assign_pay_cycles_from_salary` doesn't filter by owner.** It collects every transaction whose `final_category == "Income > Salary"` regardless of `owner`. In a single-owner setup that's fine, but if you ever add a partner with their own pay date, cycles will smear. Easy fix when needed.
- **`review.run_interactive` skips `assign_pay_cycles_from_salary` on its post-review re-categorisation pass** (`review.py:281` calls `apply_rules` directly). After `finance review`, `pay_cycle` won't reflect any new salary classifications until you next run `finance categorize`. Minor, but worth either fixing or documenting.
- **`_account_type_from_akahu` matches "invest" as a substring** — fine for NZ but it would mis-classify e.g. "Investec" or similar.
- **`OWNER_DEFAULT = "edi"`** is hardcoded in `config.py`. Single-user app, fine — but it's also the silent fallback inside `normalise_transactions` when an account isn't in `config/accounts.json`, which means an untagged account quietly attributes to "edi". Consider raising or warning instead.
- **Timezone handling.** Akahu returns UTC ISO timestamps; `_parse_iso_date` takes the date portion, so a transaction at 11pm UTC may land on the wrong NZ calendar day (and therefore in the wrong pay cycle). Probably acceptable for a coarse-grain spending dashboard, but worth a docstring note.
- **`config/accounts.json` is empty by default** (just a `_comment`). The `contributions_map.json` references display names like `"Sharesies — Edi's Investments"` that only exist once the user has populated `accounts.json`. Until then, contribution stats silently won't match. The `find_snapshot_anchor` substring fallback partially saves this, but a friendly warning when `account_map` is empty after `finance accounts` would help first-time setup.

## Tests

- **Currently 101 passed, 0 skipped, 0 warnings, ~0.8s.** That's a great place to be.
- **No CLI integration tests.** A handful of `subprocess.run(["finance", "spend", "month", "--from", "..."])` smoke tests over the shipped fixtures would catch argparse wiring breaks.
- **No Akahu client tests.** Easy to add with `requests-mock` or `responses`. Retry behaviour and pagination both have real branches that aren't exercised.
- **`assign_pay_cycles_from_salary` is untested.** It's a non-trivial piece of logic and central to the cycle semantics.
- **`apply_rules` × `akahu_map` interactions are untested.** All `apply_rules` tests pass `akahu_map=None` (the default). Worth at least one test that hits the `akahu_map` hit and `akahu_map: None → ignore` paths.
- **Snapshot/golden tests would catch shape drift.** A single `test_categorise_snapshot` that pins the full categorised output against the fixtures would fire on accidental schema changes.

## Security & secrets

- `.env` is gitignored. ✓
- `.env.example` carries only placeholders. ✓
- No secrets in tests or fixtures. ✓
- Anthropic API key is read only from env and only on demand. ✓
- The repo doesn't print or log token values, including in `setup_logging`. ✓
- Minor: `config/accounts.json` would contain Akahu account IDs once filled in. They aren't credentials but they do identify your bank accounts; consider keeping that file out of any shared repo (gitignore line is currently `data/` only).

## Quick-win checklist

These are the changes I'd queue first — small, low-risk, high payoff:

1. Fix README links: remove or restore `REBUILD_PLAN.md` and `legacy/`. Update the test count and CLI reference.
2. Delete dead code (`_stub`, unused `defaultdict` import in `cmd_spend_cat`, dead conditional in `cmd_review`).
3. Add a page cap + `Retry-After` handling in `akahu._paginate` / `_get`.
4. Test `assign_pay_cycles_from_salary` and the `akahu_map` paths of `apply_rules`.
5. Move the contribution-basis logic out of `cmd_investments` into `net_worth.py` and add tests for the "ledger vs anchor" decision.
6. Warn loudly when `config/accounts.json` is empty after a successful `finance accounts` (you already detect this — escalate the message).

## Larger themes for ROADMAP.md

These are bigger and live in [`ROADMAP.md`](./ROADMAP.md):

- Split `cli.py` into per-command modules.
- Add a JSON/CSV output mode and a `--quiet` flag for scripting.
- A real dashboard (single-file HTML, or a small Streamlit/FastAPI page) — the project is called `finance-dashboard` after all.
- Multi-user / partner support (owner-aware salary inference, per-owner budgets).
- Optional `ruff`/`mypy`/CI bring-up.
