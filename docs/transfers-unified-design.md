# Transfers in the ingestion pipeline — review & unified design

**Status:** proposal for review
**Author:** code review pass, May 2026
**Scope:** how `finance` recognises, classifies and propagates transfers across budgeting, net worth, savings and debt views.

---

## 1. How transfers work today

There is no first-class notion of "transfer" anywhere. Every consumer reasons about transfers through a different side door, and they don't agree with each other.

### 1.1 Ingestion (`finance/transform.py`)

`normalise_transactions` flattens Akahu's payload into one row per leg. The shape includes `account_id`, signed `amount`, `description`, `merchant`, `akahu_category` — and that's it. Nothing about counter-parties, pairs, or whether this leg is part of a larger movement. The two sides of an internal transfer arrive as two completely independent rows (one negative on the source account, one positive on the destination), and the pipeline has no mechanism to know they belong together.

### 1.2 Categorisation (`finance/categorise.py` + `config/`)

A transaction is "a transfer" only if a regex hand-written by the user happens to flag it. The cascade in `apply_rules` produces two possible dispositions for what we'd colloquially call a transfer:

1. **`ignore: true` → `final_category = "Ignored"`, `category_source = "ignore"`.** This is what most existing rules do for internal moves and investment contributions (`Sharesies`, `Whai Rawa`, `From 02-1248-0736120-031`, `TRANSFERWISE TYLA MARIE S`, `Squirrel P2P Trustee`, …). The Akahu category map echoes this — financial-broker, super-fund, and bank categories all map to `null`, which the cascade treats as `ignore`.
2. **`category: "Transfers > …"`.** The taxonomy declares `Transfers` with `Internal` and `Savings` sub-children (`config/categories.json` lines 57-60), but only two rules in `category_rules.json` actually use it: `Rapid Save INTERNET XFR → Transfers > Savings`, and `Tyla Euro → Transfers`.

Both paths are pattern-driven, and the AI prompt in `ai.py` (line 40) actively trains Haiku to suggest `ignore: true` for "internal transfers, investing platforms like Sharesies/Hatch, KiwiSaver providers" — entrenching disposition (1).

### 1.3 Spending rollups (`finance/spending.py`)

`is_spend()` excludes `is_ignored()` and `final_category_top == "Income"`. So:

- Disposition (1) — `Ignored` — is correctly omitted from spend/income totals.
- Disposition (2) — `Transfers > Savings` — is **counted as spend** whenever `amount < 0`. A $500 sweep from spending into a high-interest savings account currently inflates "spend this cycle" by $500. The `Transfers` top-level category exists in the taxonomy but the spending math treats it as ordinary outflow.

### 1.4 Budget (`finance/budget.py`)

`status_for_period` only considers transactions for which `is_spend()` is true. Same hole: a transfer that ends up under `Transfers > Savings` would happily roll into a budget line, but the more common `ignore: true` path correctly skips the budget.

### 1.5 Net worth (`finance/net_worth.py`)

Net worth is reconstructed from balance **snapshots**, not transactions, so a properly-paired internal transfer is invisible to net-worth math (which is correct — your total didn't change). But the module also runs `contributions_by_account`, which **re-reads the raw transaction list** with its own regex (`config/contributions_map.json`) to count Sharesies / Whai Rawa / Squirrel contributions. That regex is logically a duplicate of the `ignore: true` regex in `category_rules.json`: both files have an entry pattern matching "sharesies", "Whai Rawa", "squirrel". Today they coincidentally line up; nothing structural keeps them in sync.

`investment_return_summary()` even has dedicated logic (branches 1, 2, 3, lines 413-498) to reconcile "ledger total" with "snapshot anchor" — that complexity exists precisely because there is no canonical source of truth for "money sent into this investment account".

### 1.6 Debt (`finance/debt.py`)

`payments_in_period` does the same trick again: another regex file (`debt_payments_map.json`), independently maintained, scanning the same transaction stream. It's also blind to whether the transaction was already categorised as `Housing > Mortgage` (which the rule on line 1073 of `category_rules.json` would do for any description containing "Rent" — easy collision). A mortgage payment that hits a real home-loan liability tracked in `debts.json` therefore risks being counted three times: once as Housing spend, once as debt paydown, and once via the liability balance that already moved in the snapshot.

### 1.7 Goals, rollover, forecast

These rely on `is_spend` / `is_income` from `spending.py`, so they inherit whatever bias the categoriser produced. Forecast's `derive_savings_rate` computes `avg_income − avg_spend` per cycle — if any internal sweep into savings leaked through as spend, savings rate is understated; if any reimbursement leaked through as income, savings rate is overstated.

### 1.8 Summary of the holes

The same conceptual question — "is this movement spending, income, an internal move, or a settlement?" — is answered independently in five places (category rules, akahu map, contributions map, debt payments map, AI prompt), and they cannot disagree without producing wrong totals. The user is the synchronisation layer.

Concrete bugs / smells this creates:

| # | Bug | Why it happens |
|---|---|---|
| 1 | `Transfers > Savings` rule counts negative amounts as spend | `is_spend` only excludes `is_ignored`, not the `Transfers` top-level |
| 2 | Mortgage payment double-counted in budget vs liability | Categorised as `Housing` *and* matched by `debt_payments_map` |
| 3 | Sharesies / KiwiSaver inflows must be configured in two files that can drift | `ignore` rule + `contributions_map.json` |
| 4 | Reimbursement from a flatmate is "Income > Reimbursement" | Boosts gross income; no concept of `external_in` that nets against a prior `external_out` |
| 5 | Edi ↔ Tyla settlements are silently ignored | Loses the ability to tell whether a household member is a net giver or receiver |
| 6 | Foreign-currency self-transfers are ignored one txn at a time | Eleven separate `FX: EUR …` regex rules in `category_rules.json` |
| 7 | If only one side of an internal transfer is recognised, totals desync | No pair-matching; the orphan leg gets counted as spend or income |
| 8 | Net-worth contributions logic has three-branch fallback to compensate for missing data | Direct symptom of having no canonical "what was contributed" field |

---

## 2. Proposed unified model

### 2.1 The three roles

Every transaction is assigned exactly one **`transfer_role`** at ingestion. Three values, mutually exclusive:

| role       | meaning                                                            | counts as spend | counts as income | moves net worth | impacts savings rate |
|------------|--------------------------------------------------------------------|:---:|:---:|:---:|:---:|
| `spend`    | Money leaves the household (groceries, rent, fuel, a meal you paid for that may or may not get reimbursed) | ✓ | – | – (already reflected in balance snapshot) | – |
| `income`   | Money enters the household categorised under `Income` (salary, IRD refund, interest, parental gift, one-off reimbursement) | – | ✓ | – | + |
| `internal` | Money moves between accounts the household owns (spending → savings, contribution to Sharesies, mortgage payment to one's own home-loan account, Edi ↔ Tyla settlement) | – | – | – (both legs cancel) | – |

Settlements (reimbursements from flatmates, friends covering you back, etc.) are not a separate role — they're handled by category tagging, see §6.

### 2.2 `transfer_kind` (only when `role == "internal"`)

Internal moves matter for the *savings / net-worth* lens, even though they don't affect spend/income. A second narrower enum:

- `savings_in` / `savings_out` — to/from a savings bucket
- `investment_contrib` / `investment_withdraw` — to/from Sharesies / Whai Rawa / KiwiSaver / Hatch / Squirrel
- `debt_payment` — to a tracked debt (credit card, mortgage, student loan, personal loan, auto loan)
- `cc_purchase_clearing` — credit-card direct-debit (a specialised `debt_payment`)
- `fx_self` — to/from one's own foreign-currency account *(rare now the household is back in NZ; kept in the enum but no MVP tooling around it)*
- `spousal_settle` — Edi ↔ Tyla settlements inside the household. Tyla's accounts are connected, so the pair-matching pass picks these up automatically with no user configuration.
- `other_internal` — fallback

This is the single source of truth that today's three regex files (`category_rules.json` ignore rules, `contributions_map.json`, `debt_payments_map.json`) are independently maintaining.

### 2.3 New transaction shape

Additive fields, written by `transform.py`:

```jsonc
{
  // existing fields unchanged …
  "amount": -500.00,
  "description": "From 02-1248-0736120-031",
  "account_id": "acc_cmorx8ntm000002ky5onk29ns",

  // NEW
  "transfer_role":      "internal",                        // one of the five
  "transfer_kind":      "savings_in",                      // only when role == "internal"
  "counter_account_id": "acc_cmp3jcquh000302l147f4fys8",   // the OTHER account, when known
  "transfer_pair_id":   "pair_2026-05-03_500_a3f1",        // shared between the two legs
  "transfer_confidence":"paired"                           // paired | rule | inferred | default
}
```

`counter_account_id` and `transfer_pair_id` are populated only for `internal` transactions. For `external_in`/`external_out`, `counter_account_id` is a free-form counterparty key (bank-account-number string or merchant name) and `transfer_pair_id` is null — these almost never come from a connected Akahu account.

### 2.4 The classifier (`finance/transfers.py` — new module)

A three-layer cascade, deterministic, no I/O once configs are loaded:

**Layer A — pair matching (highest confidence).** Run as a post-pass after all months are normalised:

```
for each pair of transactions (a, b) where:
    a.account_id  ∈ config/accounts.json
    b.account_id  ∈ config/accounts.json
    a.account_id != b.account_id
    a.amount     == -b.amount          (or within FX tolerance for fx_self)
    |a.date - b.date| ≤ 2 days
    no prior pairing
→  mark both with the same pair_id, role=internal,
   counter_account_id cross-linked, transfer_kind inferred from
   the destination account's `type` field in accounts.json
   (savings, investments, kiwisaver, liability → savings_in /
   investment_contrib / debt_payment etc.)
```

This handles every transfer between two Akahu-connected household accounts with zero user configuration. It even handles the EUR/Wise case if Wise is connected.

**Layer B — single-leg internal transfers (config-driven).** A new `config/transfer_rules.json` replaces the scattered `ignore: true` rules. Schema:

```jsonc
[
  {
    "pattern":            "(?i)squirrel investments|squirrelinvestments",
    "counter_account":    "Squirrel",          // matches manual_balances.json or accounts.json
    "transfer_kind":      "investment_contrib",
    "priority":           150
  },
  {
    "pattern":            "TRANSFERWISE\\s+EDI",
    "counter_account":    "Wise EUR",          // declared in manual_balances.json
    "transfer_kind":      "fx_self",
    "priority":           150
  }
]
```

This is for cases where only one leg is visible (the destination is a manual account, or the counter side is in a feed you don't sync). Matched transactions become `internal` with the named counter account and a `confidence=rule` flag — slightly weaker than `paired` but still treated as a real transfer.

**Layer C — default.** Everything else falls through to today's behaviour: `transfer_role = spend` if amount < 0, `income` if amount > 0. The existing rule cascade still picks `final_category` (Salary, Groceries, etc.) on top.

(Tyla ↔ Edi settlements never reach Layer C — both account_ids are in `accounts.json`, so Layer A pair-matches them as `internal / spousal_settle` automatically. Settlements with external people are handled by category-level tagging — see §6.)

### 2.5 What changes downstream

Surgical, mostly mechanical:

| Module | Change |
|---|---|
| `transform.py` | New post-pass calls into `transfers.classify(...)`. Bump `SCHEMA_VERSION` to 2. |
| `categorise.py` | `is_spend` / `is_income` / `is_ignored` become thin wrappers over `transfer_role`. The dual `Transfers > Savings` taxonomy lines and `Ignored` label can stay for backwards compat but are derived, not authoritative. |
| `spending.py` | Adds `is_internal`. `totals()` gains an optional `net=True` view that, for each category, subtracts the sum of positive amounts (reimbursements categorised into that bucket) from gross spend — see §6 for how that works without an `external` role. |
| `net_worth.py` | `contributions_by_account` becomes a one-liner: `[t for t in txns if t.transfer_role == "internal" and t.transfer_kind == "investment_contrib" and t.counter_account_id == acc_id]`. `contributions_map.json` is deprecated. The three-branch fallback in `investment_return_summary` can collapse into a single path. |
| `debt.py` | `payments_in_period` becomes `[t for t in txns if t.transfer_kind == "debt_payment" and t.counter_account_id == debt.akahu_account_id]`. `debt_payments_map.json` is deprecated. Removes the Housing-vs-mortgage double-count. |
| `forecast.py` | No code change — it already routes through `is_spend`/`is_income`, which are now accurate. Savings rate is automatically corrected. |
| `goals.py` | No change. |
| `review.py` / `ai.py` | The "ignore?" decision becomes "what kind of move?". AI returns `transfer_role` (+ optional `transfer_kind`). The existing `ignore: true` rule format keeps working as a legacy escape hatch with a deprecation log. |

### 2.6 Why this works for both lenses

**Budgeting lens.** A budget cares only about `transfer_role == "spend"` for outflows and `"income"` for inflows. Internal moves and settlements disappear from cycle rollups without any patch-up logic. The optional `external_in` netting view lets the user see "I spent $480 on dinners but $180 came back from friends → effective $300" — something the current model cannot express.

**Net-worth / savings lens.** Net worth itself remains snapshot-driven, but every consumer that needs a transaction-derived number — investment contributions, debt paydown, savings rate, goal funding velocity — now reads directly from a structured `transfer_role` + `transfer_kind` + `counter_account_id` triple. No more parallel regex files, no more drift between "what's ignored for spend" and "what counts as contribution".

The same field also makes household-level reporting honest: a spousal settlement is `internal/spousal_settle`, so when reporting at the household level it nets to zero; when reporting at the per-owner level (Edi only) it correctly shows up as an outflow with a clearly-labelled counterparty.

---

## 3. Migration plan

Four phases, each individually shippable, none breaks existing data.

### Phase 1 — additive schema, no behaviour change

- Bump `store.SCHEMA_VERSION` from 1 → 2.
- Add the new fields to the normaliser, defaulted from sign (every txn gets `transfer_role` = `spend` or `income` based on amount sign; `transfer_kind`, `counter_account_id`, `transfer_pair_id` left null).
- `_load_records` already handles legacy schemas gracefully — old files keep loading; new writes get the new fields.

### Phase 2 — detection

- Implement `finance/transfers.py` with `classify_pairs`, `classify_via_rules`, `classify_settlements`.
- Add `config/transfer_rules.json` and `config/settlements.json` (start empty; let the user backfill).
- Auto-migrate existing `ignore: true` rules in `category_rules.json` whose pattern looks like an account-number reference (e.g. contains `\d{2}-\d{4}-\d{7}-\d{3}`) into seed entries in `transfer_rules.json` with `transfer_kind = other_internal`. Log every migration.

### Phase 3 — switch readers

- Update `spending.is_spend/is_income/is_ignored` to consult `transfer_role` first, falling back to the legacy `Ignored` label only when `transfer_role` is absent (data not yet re-categorised).
- Update `net_worth.contributions_by_account` and `debt.payments_in_period` to read structured fields; keep regex-file fallback behind a deprecation warning.
- Run the full test suite plus new property tests (see §4).

### Phase 4 — clean up

- Delete `contributions_map.json` and `debt_payments_map.json` once the user has re-synced.
- Rename the `Transfers` top-level taxonomy category to `Settlements` (or remove entirely, since `transfer_role` carries the same information without the spend-counting risk).
- Update `ai.py` system prompt to teach the model the new `transfer_role` vocabulary.

---

## 4. Tests to add

The existing fixture `tests/fixtures/sample_akahu_transactions.json` already has an `Internal transfer` row at +$200 (`trans_008`, account `acc_test_savings`). Extend it:

- Add the matching `-$200` debit on `acc_test_spending` the same day → pair-matching unit test.
- Add a Sharesies contribution (-$250, description `DC- SHARESIES NOMINEE LI Shares`) on `acc_test_spending` → rule-based internal classification.
- Add a reimbursement scenario: -$50 spend at a restaurant on day 1, +$25 from a friend on day 3 → external_out / external_in.
- Add a mortgage payment from spending → home-loan akahu account → debt_payment classification, with an assertion that the txn does **not** show up as Housing spend.

Property tests:

- For every transaction with `transfer_role == "internal"` and `transfer_pair_id` set, the matching pair exists and `a.amount + b.amount == 0`.
- For every cycle, `Σ amount where role == "internal"` across all household accounts is exactly 0.
- `is_spend(t) ⊕ is_income(t) ⊕ is_internal(t) ⊕ (positive_in_non_income_category(t))` is True for every transaction (mutually exclusive, totally exhaustive — the fourth bucket is where reimbursements live).

---

## 5. Resolved decisions

1. **Tyla is in scope.** Both owners are part of the same household, so Edi ↔ Tyla movements are always `internal / spousal_settle`. The pair-matching pass in §2.4 Layer A will detect them automatically whenever both legs land in connected Akahu accounts, since both `account_id` values appear in `config/accounts.json`. No user-side configuration needed beyond the existing account map.

2. **Reimbursements are handled via category tagging, no `external_*` role.** Matching a +$25 from Anahera to a specific -$50 dinner is unreliable, so the model doesn't try. Settlements are categorised into the underlying spend bucket (`Eating Out`), where they sit in the dead zone between `is_spend` and `is_income` — neither inflating spend nor boosting income — and the `--net` view sums them on demand. See §6 for the full strategy. This collapses the role enum from five values to three.

3. **FX self-transfers are de-prioritised.** Now that the household is back in NZ, `fx_self` is rare enough to drop from the MVP. The existing eleven hand-written `FX: EUR …` ignore rules in `category_rules.json` can be left as-is during migration — they'll be auto-promoted to `transfer_role = internal, transfer_kind = fx_self, transfer_confidence = rule` in Phase 2, but no new tooling, no FX P&L surfacing, no special handling. If the user opens a Wise account again later, this can be revisited.

---

## 6. Reimbursement strategy (no auto-pairing, no new role)

The model deliberately does **not** try to bind a reimbursement to its underlying spend transaction. Auto-matching by amount + time window is brittle (amounts often differ — splitting a $52 dinner three ways doesn't produce clean numbers; timing can range from hours to months; descriptions rarely cross-reference). Instead, reimbursements are handled entirely through the existing category machinery, with one small `spending.totals()` extension.

### 6.1 The trick

`is_income()` is defined as `final_category_top == "Income"`. `is_spend()` is defined as `amount < 0 AND not is_ignored AND final_category_top != "Income"`. Notice what falls between the cracks: **a positive amount categorised as anything other than `Income`** is neither income nor spend. The system already has this dead zone; we just use it on purpose.

So a regular settler's inflow is categorised into the *underlying spend category* (e.g. `Eating Out`) rather than `Income > Reimbursement`. Effect:

- The +$25 from Anahera does **not** count as income → savings rate isn't artificially boosted.
- The −$50 dinner that Anahera was part of stays in `Eating Out` spend → today's gross view is preserved.
- The data is now in the right shape to compute a net view on demand.

### 6.2 Configuring a settler

Two options, both pure additions to `category_rules.json` — no new file needed:

```jsonc
// Option A: rule per counterparty, full control
{
  "pattern":  "Anahera\\s+Acheson",
  "category": "Eating Out",
  "priority": 110
}

// Option B: one-off Venmo from a colleague — leave as today
{
  "pattern":  "Sarah Smith Lunch",
  "category": "Income > Reimbursement",   // this DOES boost income, matches today
  "priority": 100
}
```

The user picks per counterparty. A flatmate who settles $200/month for groceries → Option A with category `Groceries`. A colleague's one-time $30 lunch repay → Option B as today. The structural model treats both identically — only the category differs.

### 6.3 The `net=True` budget view

`spending.totals()` and the budget reporter gain an opt-in net view. For each category, it subtracts the sum of positive-amount transactions in that category from the gross spend:

```python
def category_net(txns, category):
    spend = sum(-t["amount"] for t in txns
                if t["final_category"] == category and t["amount"] < 0)
    inflow = sum(t["amount"] for t in txns
                 if t["final_category"] == category and t["amount"] > 0)
    return {"gross": spend, "reimbursed": inflow, "net": spend - inflow}
```

CLI output:

```
Eating Out (gross): $480
  − reimbursed:      $180
Eating Out (net):   $300
```

The headline budget number stays **gross** (matches what actually hit the bank account, matches today's behaviour). `--net` is opt-in.

### 6.4 The "owed" view across counterparties

This one doesn't need any data-model change either — it's a rollup grouped by merchant/description over all transactions excluding `transfer_role == "internal"`:

```
balance(merchant) = Σ outflows − Σ inflows  to/from that merchant
                  = positive  → they owe you (net)
                  = negative  → you owe them
                  = ~zero     → square
```

A `finance settlements` command (or section of `finance spend`) renders this as a small table. It works on **every** counterparty in the data, not just configured ones, which surfaces patterns the user might not have noticed: "huh, I'm net +$240 with Anahera this year, didn't realise that."

### 6.5 What's lost vs the five-role model

- **Savings rate is slightly off for one-off reimbursements left as `Income > Reimbursement`.** If you forget to add a regular settler to a rule, their +$200/month inflates income and your savings rate looks ~1pp worse than reality. This is recoverable: add the rule, re-run `finance categorize`, fixed.
- **You can't say "this $25 reimbursed that $50 dinner specifically".** You can say "Anahera and I are net $30 over the year" and "Eating Out net was $300, not $480".

For a personal-finance dashboard these are the right trade-offs: the dead-zone trick gives the same numerical answers as the five-role model for any counterparty configured in `category_rules.json`, with no new data structures, no new config file, no new role enum, and no new predicates.
