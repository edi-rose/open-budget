# Debt tracking

This page describes how to configure and use the debt-tracking feature.

---

## Quick start

1. Open `config/debts.json`.
2. Remove (or keep) the `_comment` template entry and add your debts.
3. Run `finance debt` to see your summary.
4. Run `finance debt payoff "Home Loan"` for a payoff drilldown.

---

## `config/debts.json` schema

Array of debt objects.  The file ships with only a `_comment` template — the
`finance debt` command handles an empty array gracefully.

### Fields

| Field | Type | Required | Description |
|---|---|---|---|
| `name` | string | ✅ | Unique label shown in the CLI and HTML report. |
| `type` | string | ✅ | One of `home_loan`, `student_loan`, `credit_card`, `personal_loan`, `auto_loan`, `other`. |
| `balance` | number | ✅ (or `akahu_account_id`) | Current outstanding balance, stored **positive**. |
| `rate` | number | ✅ | Annual interest rate as a decimal. `0.0649` = 6.49%. Use `0` for interest-free. |
| `monthly_payment` | number | ✅ | Scheduled minimum payment per month. |
| `owner` | string | — | Optional. Name of the person responsible (e.g. `"edi"`). |
| `lender` | string | — | Optional. Name of the lending institution. |
| `akahu_account_id` | string | — | Optional. If set, the live balance is pulled from the most recent Akahu snapshot instead of using the static `balance`. |
| `term_months_remaining` | integer | — | Optional. Remaining loan term in months. Derived from amortisation math when omitted. |
| `start_date` | string | — | Optional. ISO date (`YYYY-MM-DD`) when the debt was taken out. |
| `credit_limit` | number | — | Optional. Credit card limit, for utilisation display. |
| `auto_deducted` | boolean | — | Set `true` for debts repaid via payroll (e.g. NZ student loans). These never appear in your bank feed, so the "paid this cycle" column is left blank rather than showing $0. |
| `notes` | string | — | Optional. Free-text notes shown in the report (e.g. `"Fixed until 2027-08"`). |

### Worked examples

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

---

## `config/debt_payments_map.json` schema

Optional.  Maps a transaction description regex to a debt name so the
"paid this cycle" column is populated from your real bank feed.

```json
[
  { "debt": "Home Loan",    "pattern": "MORTGAGE" },
  { "debt": "Visa",         "pattern": "VISA\\s+PAYMENT" }
]
```

| Field | Type | Description |
|---|---|---|
| `debt` | string | Must exactly match the `name` field of a debt in `debts.json`. |
| `pattern` | string | Python `re` regex, case-insensitive, matched against the transaction description. |

If you don't have this file, or if no patterns match, "paid this cycle" shows $0 for all debts (except `auto_deducted` ones, which are left blank).

---

## CLI commands

### `finance debt`

Prints a summary card (total owed, weighted average rate, total minimums, paid this cycle) and a per-debt table with projected payoff dates.

```
$ finance debt
```

### `finance debt payoff <name>`

Drilldown amortisation schedule for a single debt.

```
$ finance debt payoff "Home Loan"
$ finance debt payoff "Home Loan" --extra 200        # +$200/mo on top of minimum
$ finance debt payoff "Home Loan" --lump 10000       # apply a one-off lump sum first
$ finance debt payoff "Visa" --extra 100 --lump 500
```

Flags:

| Flag | Description |
|---|---|
| `--extra AMOUNT` | Add a monthly extra payment on top of the scheduled minimum. |
| `--lump AMOUNT` | Apply a one-off lump-sum reduction before projecting. |

---

## Amortisation formula

Standard loan amortisation:

```
n = −log(1 − r·P/c) / log(1 + r)
```

Where:
- `P` = current balance
- `r` = monthly interest rate (`annual_rate / 12`)
- `c` = monthly payment
- `n` = months to payoff (ceiling)

For zero-rate debts: `n = ⌈P / c⌉`.

A payment that doesn't cover the monthly interest (`c ≤ r·P`) will never retire the debt — `finance debt payoff` warns clearly in this case.

---

## Empty-state behaviour

Every command and the HTML report handle the zero-debts case cleanly:

- `finance debt` — prints a friendly warning with instructions to edit `config/debts.json`.
- `finance debt payoff` — same.
- HTML report — renders a placeholder card ("No debts configured") instead of a broken section.
- `finance forecast` — uses a flat-zero liability schedule (same as no debts at all).

---

## Integration with net worth and forecast

- **Net worth snapshot** — debts without an `akahu_account_id` are automatically emitted as synthetic `liability` rows so `total_liabilities` and `net_worth` remain accurate.  Debts *with* an Akahu account ID are already captured from the live feed.
- **Forecast** — when debts are configured, the net worth projection uses a declining liability schedule (the amortisation curve across all debts) rather than a static liability figure.  This means a 30-year forecast correctly shows the mortgage being paid off.

---

## Open-source / new-user checklist

- `config/debts.json` ships as an empty array — running the tool for the first time doesn't fail.
- No real balances, rates, or account IDs are committed to the repo.  All fixtures use synthetic data.
- Akahu-specific behaviour (`akahu_account_id`) is opt-in; the feature works for users with no Akahu connection.
- `manual_balances.json` liability entries continue to work — migration to `debts.json` is optional.
