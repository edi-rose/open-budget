# AGENTS.md

Onboarding for future AI agents working in this repo. Read this first; it's short
on purpose and points to the right files for everything else.

## What this is

A local-only Python CLI called `finance`. It pulls personal banking data from
[Akahu](https://www.akahu.nz/) (an NZ open-banking aggregator), stores everything
as plain JSON on disk under `data/`, and exposes spending, budgeting, debt,
investments, net-worth, forecasting, goals, and an HTML report as subcommands.

Design ethos: **pure functions in the core, I/O at the edges, thin CLI shims.**
Every artefact (raw transactions, derived data, config) is hand-readable and
`git diff`-able so iteration with an AI in the loop is fast.

Entry point: `pyproject.toml` registers `finance = "finance.cli:main"`.

## Layout

```
finance-dashboard/
├── pyproject.toml          # package metadata, ruff + mypy + pytest config
├── .env                    # secrets (gitignored)
├── .env.example            # template
├── README.md               # human-facing docs (CLI reference, quick start)
├── ROADMAP.md              # Now / Next / Later — current position lives here
├── REVIEW.md               # recent code review (rationale for items in ROADMAP)
├── DEBT_PLAN.md            # design notes for the debt module
├── FEATURE_RESEARCH.md     # exploration notes
├── docs/                   # per-module deep docs (debt.md, transfers-unified-design.md)
├── config/                 # hand-edited JSON — gitignored but the source of truth for behaviour
├── data/                   # generated, gitignored
│   ├── raw/                # transactions/YYYY-MM.json, balances/YYYY-MM-DD.json, accounts.json
│   └── derived/            # transactions_categorised.json (rebuilt from raw + config)
├── finance/                # the package
│   ├── cli/                # thin argparse shims, one file per command group
│   ├── config.py           # path constants, env loading, pay-cycle helpers
│   ├── akahu.py            # REST client (retries, pagination, 429 handling)
│   ├── transform.py        # pure: Akahu shape → internal shape
│   ├── categorise.py       # rules, taxonomy, apply, validate
│   ├── spending.py         # filters + rollups + trend matrix
│   ├── budget.py           # period progress + status_for_period
│   ├── debt.py             # Debt dataclass, amortisation, payoff projections
│   ├── forecast.py         # net-worth / spend projections
│   ├── goals.py            # savings-goal tracking
│   ├── rollover.py         # carry-over between cycles
│   ├── transfers.py        # detect inter-account transfers
│   ├── net_worth.py        # snapshots, totals, trends, contributions
│   ├── report_html.py      # pure: dicts → self-contained HTML string
│   ├── store.py            # JSON I/O for raw + derived (schema-versioned)
│   ├── review.py           # interactive merchant review
│   ├── ai.py               # Anthropic API wrapper (Claude Haiku, optional)
│   └── reporters.py        # rich table/kv/JSON/CSV rendering
└── tests/                  # ~300 unit tests, pure + fast (~5s)
```

The split is the point. Touching the core modules (`transform`, `spending`,
`budget`, `categorise`, `net_worth`, `report_html`, `debt`, `forecast`,
`goals`, `rollover`, `transfers`) should never require network or filesystem
mocks — they take dicts in and return dicts out. I/O lives in `store`,
`akahu`, and `ai`. CLI files in `finance/cli/` should be thin: parse args,
load data, call a pure function, render via `reporters`.

## Running things

```bash
# Setup (one time)
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env        # fill in AKAHU_USER_ACCESS_TOKEN + AKAHU_APP_ID_TOKEN

# Daily loop
finance sync                # pull last 90 days (use --full for all history)
finance categorize          # apply config/category_rules.json → data/derived/
finance spend               # default: current pay cycle
finance report              # open self-contained report.html
```

See `README.md` for the full CLI reference table. Every command supports
`--format {table,json,csv}`, `--quiet`, and `--no-color`. Spend subcommands
take `--from`, `--to`, `--owner`, `--category` filters. Most analysis
commands accept `--ai` (and `-m "question"`) to append a Haiku-generated
plain-English commentary.

## Tests, lint, types

```bash
pytest                  # ~300 tests, ~5s, all green
ruff check .            # lint + import order
ruff format .           # formatter (line-length 100, target py310)
mypy                    # strict, but opt-in per module (see pyproject.toml)
```

CI (`.github/workflows/ci.yml`) runs all three on Python 3.10 and 3.12 for
every push and PR. **Don't merge red.** New core modules should be added to
the `[tool.mypy] files = [...]` list once they're fully annotated.

Test fixtures live in `tests/fixtures/`. The pattern is one `test_<module>.py`
per core module, plus `test_cli_smoke.py` for end-to-end subprocess smoke
checks on every offline command.

## Conventions

- **Pure first.** If you're tempted to add I/O or `argparse` to a core module,
  put the logic in a helper that takes/returns plain data and call it from the
  CLI shim instead. `test_*.py` should be readable without mocks.
- **JSON is the API.** All on-disk files are stamped with `"_schema": <n>`.
  `store.py` checks on load and warns on legacy unversioned files. Bump the
  schema and add a migration test if you change the shape of anything in
  `data/` or `config/`.
- **Pay cycles, not calendar months.** A "cycle" is the window from one
  salary deposit to the next, labelled `YYYY-MM` of the pay date.
  `assign_pay_cycles_from_salary` re-stamps every transaction once a
  `Income > Salary` rule matches. If you add a new aggregation, default to
  the current pay cycle — see how `spending.period_summary` does it.
- **Multi-owner.** `OWNER_DEFAULT` is configurable via
  `FINANCE_DEFAULT_OWNER`. Per-owner budgets use `"Groceries:edi": 200` keys.
  Pay cycles are computed per owner.
- **Rich for tables, plain stdout otherwise.** `--no-color` and `--quiet` must
  produce redirection-safe output. `reporters.py` is the single place where
  rendering happens.
- **Line length 100, ruff defaults.** `E501` is intentionally ignored — let
  the formatter handle wrapping.

## Things NOT to do

- **Never commit `data/`, `config/`, or `.env`.** All three are gitignored.
  `config/` is local because it contains real account IDs and personal
  category rules; if you need to ship config changes, document them in a
  `docs/` markdown file or in code defaults, not by committing the JSON.
- **Don't call Akahu in tests.** Use fixtures under `tests/fixtures/` and
  inject through pure functions. `tests/test_cli_smoke.py` shows how to run
  offline-safe CLI checks.
- **Don't widen the type-check surface silently.** Adding a new file to
  `[tool.mypy] files` is a deliberate step — only do it once the module is
  fully `--strict`-clean.
- **Don't expand `cli.py` back into a monolith.** It was deliberately split
  into `finance/cli/<command>.py`; the old `finance/cli.py` is a 5-line
  deprecation stub.
- **Don't reach for a database.** JSON on disk is a feature, not a
  limitation. If you need indexing, write a derived JSON file under
  `data/derived/`.

## Adding a new command

1. Create `finance/cli/<name>.py` with a `cmd_<name>(args, ctx) -> int`
   function. Keep it thin: load config + data, call a pure function in
   `finance/<name>.py`, hand the result to `reporters`.
2. Wire it up in `finance/cli/__init__.py`: import the `cmd_*` function and
   add an `add_parser` block in `build_parser`.
3. Put the actual logic in a new `finance/<name>.py` (pure functions,
   dataclasses, no I/O).
4. Add `tests/test_<name>.py` with unit tests against the pure module, and
   one smoke test in `tests/test_cli_smoke.py`.
5. Update `README.md` (CLI reference table + quick start block if user-facing)
   and `ROADMAP.md` (tick the item off, add follow-ups).

## Adding a new category rule

The fast path is `finance review` (or `finance review --ai` for Haiku
pre-fills). It walks uncategorised merchants ranked by spend and appends to
`config/category_rules.json` for you. Hand-edit the file directly only when
you need ordering control — rules are evaluated in array order, first match
wins. Then `finance categorize` to re-apply, `finance validate` to confirm
every rule's `category` is in `config/categories.json`.

## Secrets

Everything sensitive lives in `.env` (gitignored). The shape:

- `AKAHU_USER_ACCESS_TOKEN` + `AKAHU_APP_ID_TOKEN` — required, from
  <https://my.akahu.nz>. Each user has their own paired tokens; you cannot
  mix tokens from different apps.
- Suffixed pairs for multi-user: `AKAHU_USER_ACCESS_TOKEN_EDI` /
  `AKAHU_APP_ID_TOKEN_EDI`, `..._TYLA`, etc. The suffix (lowercased) becomes
  the owner label.
- `ANTHROPIC_API_KEY` + optional `ANTHROPIC_MODEL` (default
  `claude-haiku-4-5`) — only needed for `--ai` flags. If unset, all
  AI-flavoured commands silently fall back to manual mode.
- `FINANCE_DEFAULT_OWNER` (default `edi`) — owner label assigned to
  unsuffixed Akahu tokens.
- `LOG_LEVEL` — `INFO` by default; `DEBUG` for Akahu request tracing.

## Where to look when stuck

- New to a module? Read the corresponding `tests/test_<module>.py`. They
  document the intended shape better than the prose.
- Schema unclear? Open a real file under `data/raw/` or `config/` — they're
  intentionally human-readable.
- Roadmap unclear? `ROADMAP.md` has a "Current position" line at the top
  that's kept up to date.
- Module-specific design notes? `docs/debt.md` and
  `docs/transfers-unified-design.md` are worth reading before touching
  those modules.
