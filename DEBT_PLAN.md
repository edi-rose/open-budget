# Plan — Add debt as a first-class concept

Companion to `ROADMAP.md`. Scope: any user-tracked debt — home loan, student loan, credit card, personal loan, etc. Designed to slot into the existing "pure functions + JSON config + thin CLI" architecture and to ship clean for an open-source release where new users start with zero debts configured.

---

## 1. Where we are today

Liabilities are already partially supported but only as a flat balance:

- `finance/net_worth.py` has `LIABILITY_TYPES = {"liability"}` and `_AKAHU_TYPE_MAP` routes `CREDITCARD` and `LOAN` to it.
- `config/manual_balances.json` can hold rows with `"type": "liability"`.
- `net_worth_totals` computes `total_liabilities` and `net_worth = assets − liabilities`.
- `forecast.py` keeps liabilities static (no growth, no paydown) and subtracts them from the projected net worth.
- The HTML report and CLI net-worth output don't surface debts as a dedicated section — they only roll up into the `by_type` table.

Gaps: no per-debt interest rate, no minimum/scheduled payment, no remaining term, no payoff projection, no repayment progress, no link from transactions to debt accounts, and no dedicated debt view in the report.

---

## 2. Target user experience

After this work, anyone running the dashboard should be able to:

1. Start with `debts.json` containing only a `_comment` template — running `finance debt` cleanly says "no debts configured — see `config/debts.json`."
2. Add any number of debts of any type (home loan, student loan, credit card, personal loan, "other") by editing one JSON file.
3. Run `finance debt` and see a summary card per debt plus a totals card (total owed, weighted average rate, total monthly minimums).
4. See debts in the HTML report as a dedicated "Debt" section, between Net Worth and Forecast — and have that section politely disappear when no debts are configured.
5. Optionally pull credit-card and home-loan balances automatically from any connected open-banking account (Akahu in our case; the field is just `akahu_account_id`, which is generic enough for a fork to repurpose).
6. Get a simple payoff projection per debt: "at current minimum, paid off by July 2041" and "at $X extra per month, paid off Y months sooner."
7. See net worth reflect debt accurately (already works) and have the forecast subtract a *declining* liability rather than a static one (improvement).

The empty case is a feature, not an afterthought: every command, the report section, and the tests need to exercise the zero-debts path.

---

## 3. Data model

### 3.1 New config file: `config/debts.json`

Hand-edited, structured like the other config files. **Ships as an empty array with only a `_comment` template.** One entry per debt.

```json
[
  {
    "_comment": "Each debt: name, type, balance OR akahu_account_id, rate (annual decimal), monthly_payment. Owner is optional. type ∈ {home_loan, student_loan, credit_card, personal_loan, auto_loan, other}. Balance can be omitted if akahu_account_id is set — it'll be sourced from the most recent snapshot. Delete this comment block once you've added your first debt."
  }
]
```

The README and a new `docs/debt.md` will show two or three fully-worked example entries that users can copy in. The shipped file stays empty.

Worked example (for docs only, not committed to `config/`):

```json
[
  {
    "name": "Home Loan",
    "type": "home_loan",
    "owner": "alex",
    "lender": "Example Bank",
    "balance": 412500.00,
    "rate": 0.0649,
    "monthly_payment": 2680.00,
    "term_months_remaining": 312,
    "start_date": "2022-08-15",
    "notes": "Fixed until 2027-08"
  },
  {
    "name": "Student Loan",
    "type": "student_loan",
    "owner": "alex",
    "lender": "Govt",
    "balance": 18420.00,
    "rate": 0.00,
    "monthly_payment": 0,
    "auto_deducted": true,
    "notes": "Repaid via PAYE — no transaction appears in the bank feed"
  },
  {
    "name": "Visa",
    "type": "credit_card",
    "owner": "alex",
    "lender": "Example Bank",
    "akahu_account_id": "acc_xxx",
    "rate": 0.2095,
    "credit_limit": 8000,
    "monthly_payment": 0,
    "notes": "Paid in full each cycle"
  }
]
```

Field rules:

- `balance` is **always stored positive** (debt amount). Matches the existing convention in `net_worth.py` where `total_liabilities += abs(b)`.
- `akahu_account_id` and `balance` are mutually preferred but not exclusive: if both exist, the live snapshot wins and the static value is treated as a fallback.
- `rate` is annual decimal (0.0649 = 6.49%). `0` means non-accruing (e.g. interest-free intro period, NZ-resident student loan, a 0% family loan).
- `monthly_payment` is the *minimum/scheduled* payment, not actual. Actuals come from transactions.
- `term_months_remaining` is optional. If absent and `rate > 0` and `monthly_payment > 0`, we derive it from amortisation math; if the payment can't service the interest we surface a clear warning.
- `auto_deducted` flags debts that never appear as a bank transaction (e.g. payroll deductions). Tells the "paid this cycle" view to omit the row rather than show $0.

### 3.2 New optional config: `config/debt_payments_map.json`

Same shape as `contributions_map.json`. Ships empty:

```json
[
  { "_comment": "Map a transaction pattern (regex) to a debt name from debts.json so 'paid this cycle' picks up your real paydown. Optional." }
]
```

### 3.3 Snapshot rows already work

`net_worth.build_snapshot` already emits liability rows from Akahu and from `manual_balances.json`. The change is that *some* debts (home loan, student loan) will live in `debts.json` instead of `manual_balances.json`, so the snapshot builder gains an extra source (Section 4.1). The legacy `manual_balances.json` liability path keeps working — we don't force migration.

### 3.4 No new derived files

Debt analysis is computed on the fly from `debts.json`, the latest snapshot, and the categorised transaction log — same pattern as `spending.py`. Nothing new gets persisted.

---

## 4. Code changes

Strict adherence to the existing rule: *pure functions in the core, I/O at the edges, thin CLI shim*.

### 4.1 New module `finance/debt.py` (pure)

Mirror of `net_worth.py`'s structure.

- `load_debts(path) -> list[Debt]` — read `debts.json`, drop `_comment` entries, validate types, friendly errors on bad shape.
- `Debt` dataclass: name, type, owner, balance, rate, monthly_payment, lender, akahu_account_id, term_months_remaining, auto_deducted, start_date, credit_limit, notes.
- `resolve_current_balance(debt, latest_snapshot)` — for `akahu_account_id` debts, look up the latest snapshot row; otherwise use `debt.balance`.
- `months_to_payoff(balance, rate, monthly_payment) -> int | None` — standard amortisation, returns `None` when payment ≤ monthly interest (never amortises).
- `amortise(balance, rate, monthly_payment, months) -> list[float]` — month-by-month remaining balance.
- `payments_in_period(txns, debt_payments_map, debt, start, end) -> float` — sums real paydown for a debt over a date window (analogue of `contributions_by_account`).
- `debt_summary(debts, latest_snapshot, txns, debt_payments_map) -> dict` — composes per-debt rows + totals (total owed, weighted-average rate, total scheduled minimums, total actual paid this cycle). Returns an empty-but-well-formed dict when `debts` is empty, so every downstream renderer can treat "no debts" as the normal case.

All pure, no `Path` or I/O. Unit-tested directly.

### 4.2 Edits to existing modules

`finance/net_worth.py`

- Accept `debts.json` as an additional source for liability balances in `build_snapshot`. For any debt without an `akahu_account_id`, emit a synthetic snapshot row with `type: "liability"` so totals stay correct.
- No behaviour change when `debts.json` is empty.

`finance/forecast.py`

- Add `debt_paydown_schedule(debts, months)` returning the projected total liability balance per month.
- In `project_all_buckets`, replace the static `liability = balances.get("liability", 0.0)` with `liability_at_month(m)`. When no debts are configured the schedule is flat at zero — same result as today.
- Net-worth projection now reflects mortgage paydown when debts exist.

`finance/report_html.py`

- New `_debts_html(debt_summary)` builder, similar to `_goals_html`. Produces:
  - Cards row: total debt, weighted avg rate, total min payments, total paid this cycle.
  - Per-debt table: name, lender, balance, rate, min payment, paid this cycle, projected payoff date, % of original paid (when `start_date` known).
  - Debt-balance line chart (Chart.js) showing projected payoff curves per debt over the next 30 years — same chart pattern as `_forecast_html`.
- **Renders an empty placeholder** when no debts are configured: a single info card linking to `config/debts.json` with a one-line "add your first debt" hint. Matches how `_budget_html` and `_goals_html` already handle their empty state.
- Slot in after Net Worth, before Forecast.

`finance/cli/` — new `debt.py`

- `cmd_debt` — default view, prints the cards + per-debt table.
- `cmd_debt_payoff <name>` — drill into one debt with the amortisation schedule and an "extra payment" what-if (e.g. `--extra 200`, `--lump 5000`).
- Both commands must handle "no debts configured" with a friendly hint, not a stack trace.
- Wire into `finance/cli/__init__.py` as a top-level command.

`finance/cli/report.py`

- Pass `debt_summary` through to `render_report` so the new section appears in the HTML (or its empty placeholder).

`finance/cli/net_worth.py`

- Optional polish: break out a "Total liabilities" row when any debts exist. Cosmetic; the math already works.

### 4.3 New tests

Mirror existing patterns in `tests/`:

- `test_debt.py` — covers:
  - `months_to_payoff` (positive, infinite, zero-rate, zero-payment edge).
  - `amortise` (matches a hand-computed schedule for a known principal/rate/payment).
  - `resolve_current_balance` (snapshot vs static, akahu-id present, akahu-id missing).
  - `debt_summary` (totals + weighted rate + empty input).
- `test_forecast.py` — extend to assert net-worth projection reflects mortgage paydown when a debt is supplied, and is unchanged when none is.
- `test_report_html.py` — assert the new section renders correctly with debts and with the empty placeholder.
- `test_cli_smoke.py` — add `finance debt` to the offline smoke set, including the zero-debts case.

Target: 12–18 new tests. Keeps the suite under ~6 s.

### 4.4 Fixtures

Add `tests/fixtures/sample_debts.json` with two or three synthetic debts (home loan + credit card + zero-interest student loan) so test cases have shared, hand-verifiable inputs. No real numbers anywhere in the repo.

---

## 5. Documentation

Open-source-ready docs are part of the deliverable, not a follow-up.

- **README**: add a `Debt tracking` section near `Investments & net worth`, with a worked example, the CLI commands, and a screenshot/snippet of the HTML report.
- **New `docs/debt.md`**: full reference for the `debts.json` schema, the `debt_payments_map.json` schema, the amortisation formula used, and the empty-state behaviour.
- **`ROADMAP.md`**: tick this off under Later, after item 13.
- **`config/debts.json`** and **`config/debt_payments_map.json`**: shipped with `_comment` templates that explain the schema inline.

---

## 6. Suggested order of implementation

Each step is independently shippable and keeps the suite green.

1. **Skeleton + empty case**: create `debts.json` + `debt_payments_map.json` (empty arrays with `_comment`), add `finance/debt.py` with `load_debts`, `Debt` dataclass, and an empty-aware `debt_summary`. CLI prints "no debts configured — see `config/debts.json`". Tests cover the zero-debts path end-to-end. **~1 hour.**
2. **Amortisation math**: add `months_to_payoff`, `amortise`, unit tests verified against an external mortgage calculator. **~1 hour.**
3. **Snapshot integration**: extend `build_snapshot` to read `debts.json` for manual debts so net-worth totals pick them up automatically. **~30 min.**
4. **CLI views**: `finance debt` (summary) and `finance debt payoff <name>` (drilldown + extra-payment what-if). **~1 hour.**
5. **HTML report section**: add `_debts_html` and wire it into `render_report`, including the empty placeholder. **~1.5 hours.**
6. **Forecast integration**: replace the static liability with `debt_paydown_schedule`. **~1 hour.**
7. **Transaction linkage**: hook up `debt_payments_map.json` so "paid this cycle" works. **~1 hour.**
8. **Docs**: README section + `docs/debt.md` + roadmap update. **~45 min.**

Total: roughly a half-day of focused work.

---

## 7. Open-source-readiness checklist

Specific things to double-check before merging, given this feature ships to strangers:

- [ ] No real account names, balances, or rates anywhere in the repo (`config/`, fixtures, docs).
- [ ] Every CLI command runs cleanly with an empty `debts.json`.
- [ ] HTML report renders cleanly with no debts (placeholder card, not a broken section).
- [ ] `finance validate` flags malformed `debts.json` entries with the same style of errors used elsewhere.
- [ ] Schema versioning: stamp `debts.json` with `"_schema": 1` once we're past the experimental phase, matching item 12 in the roadmap.
- [ ] `manual_balances.json` debts continue to work — no forced migration to `debts.json`.
- [ ] Akahu-specific behaviour is opt-in (an `akahu_account_id` key); the core works for users who don't have Akahu connected at all.

---

## 8. What this plan deliberately leaves out

- **Refinance simulation** ("what if I split a mortgage 50/50 fixed vs floating?"). Reasonable next step but not v1.
- **Snowball/avalanche payoff recommendations**. Easy to add once `debt_summary` exists, but not blocking.
- **Interest-paid tracking** for tax purposes. Needs lender CSVs or a structured interest category.
- **Rate change scheduling** (e.g. "fixed until 2027-08, then revisits"). The `notes` field is a stopgap; structured rate schedules are v2.
- **Multi-currency debt**. Single-currency for v1; the existing dashboard is single-currency throughout.

All of these fit in the same `debt.py` module if/when they're wanted.
