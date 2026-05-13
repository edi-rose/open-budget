# Feature Research — Personal Finance Dashboard
*May 2026 · Research by Claude*

This document surveys what's happening across the personal finance app landscape in 2025–2026, maps those trends against this project's current capabilities, and proposes a prioritised set of new features to consider building. It is intended to complement `ROADMAP.md`, which already captures the high-level "Later" items.

---

## 1. Industry Context

The personal finance app market is growing at ~25% CAGR and is projected to reach $207 billion in 2026. The defining shift of this cycle is AI moving from a novelty into a core expectation: roughly 57% of consumers now expect their finance apps to use AI, and 78% say they are open to AI-based financial guidance. Apps that don't provide AI-driven insight are increasingly perceived as passive data dumps.

New Zealand has its own structural tailwind: the **Customer and Product Data Act 2025** brought mandatory open-banking live in December 2025 for ANZ, ASB, BNZ, and Westpac (Kiwibank follows June 2026). This project already sits on Akahu, so it is well-positioned to benefit as the regulatory regime matures and more data types become available.

---

## 2. Competitive Landscape

### Global apps

| App | Key differentiator | Notable 2026 additions |
|---|---|---|
| **YNAB** | Zero-based budgeting, behavioural change | Spending prediction engine; auto-fills known recurring bills; debt paydown snowball vs avalanche visualiser; goal tracking with monthly allocation targets |
| **Copilot Money** | AI categorisation, Apple-first polish | AI-generated monthly summaries in plain language; subscription cancellation suggestions based on actual usage frequency; natural language search; forecasting & benchmarking; chat interface |
| **Monarch Money** | Couples / shared household finance | AI cashflow forecasting (predicts end-of-month balance); multi-user collaboration; flexible budgeting modes |
| **Quicken Simplifi** | Value at low price | Refund tracker; watchlist alerts; spending plan auto-built from income + recurring bills |
| **Empower** | Free investment tracking | Portfolio allocation, performance vs benchmarks; no subscription fee |

### NZ-specific apps (all use Akahu)

| App | Strengths | Weaknesses |
|---|---|---|
| **Steady** | Conversational AI ("Can I afford dinner out this weekend?"); NZ-native merchant recognition; KiwiSaver balance on dashboard | Subscription cost ($8.99–$12.99/mo); newer entrant, less proven |
| **PocketSmith** | 30-year cashflow forecasting; calendar view; deeply customisable | Steep learning curve; less AI; complex to set up |
| **Bank apps** (ANZ, ASB, Westpac) | Free, zero setup, already connected | Single institution only; shallow insights |

**Key takeaway:** This project occupies a niche none of the above covers — local-only, CLI-driven, fully inspectable JSON, with `git diff` as the audit trail. That's a real advantage for privacy-conscious power users. The risk is feature drift: Steady in particular is shipping fast on the AI-insight side.

---

## 3. Feature Gaps Analysis

The table below maps trending features against this project's current state.

| Feature | Industry trend | Current state | Gap size |
|---|---|---|---|
| AI-generated narrative summaries | Standard in Copilot, emerging elsewhere | `--ai` flag on `review` only; no narrative output | **High** |
| Conversational queries ("Can I afford X?") | Steady's headline; Copilot chat interface | Not present | **High** |
| Subscription / recurring-charge detection | Copilot, YNAB | Not present | **Medium** |
| Spending anomaly alerts | Universal | Not present | **Medium** |
| End-of-cycle spend forecasting | Monarch, PocketSmith | Roadmap item 17 (not built) | **Medium** |
| Savings goal tracking | YNAB, Monarch | Not present | **Medium** |
| Scheduled sync + budget-over alert | Roadmap item 15 | Not built | **Medium** |
| Debt paydown visualiser | YNAB | Not present | **Low** (depends on debt data in Akahu) |
| Time-weighted investment return | Empower | Roadmap item 18 (not built) | **Low** |
| Interactive web view | All major apps | Roadmap item 14; `report.html` is read-only | **Low** |
| Multi-user / partner view | Monarch | Not present | **Low** (scope expansion) |

---

## 4. Proposed New Features

These are ordered by estimated value-to-effort, grounded in what the research found users care about most.

### 4.1 AI Weekly Digest  *(ROADMAP item 16 — now well-specified)*

**What it is:** After every sync, generate a short plain-English paragraph (2–4 sentences) summarising the cycle so far — how spend compares to baseline, which category has the biggest swing, and whether the budget is on track. Optionally surface one "action nudge" (e.g. "You're tracking $85 over on Eating Out — adjusting to match last cycle would free up $85 by payday").

**Why now:** This is the single most-praised feature in Copilot's 2026 AI summaries. The infrastructure (Claude Haiku integration via `ai.py`, categorised transaction JSON) already exists. Effort is low.

**Implementation sketch:**
- New CLI command: `finance digest [--cycle YYYY-MM]`
- Reads `data/derived/transactions_categorised.json` + `config/budgets.json`
- Builds a structured prompt (spend by category vs budget, vs prior cycle, days remaining)
- Returns a 150–200 word plain-text paragraph
- Optionally appends to `report.html` as a "This cycle in plain English" card

**Cost:** ~$0.001 per run with Haiku at current pricing (negligible).

---

### 4.2 Subscription & Recurring-Charge Detector

**What it is:** Scan transaction history for merchants that appear on a consistent cadence (weekly, fortnightly, monthly, annually) with a stable amount. Surface a `finance subscriptions` command that lists them with total annual cost and last-seen date. Flag any that haven't been seen in >60 days as "possibly cancelled."

**Why now:** Copilot and YNAB both highlight this as a top user-loved feature. Subscription creep is a universal pain point. Entirely doable from the existing JSON without any new API calls.

**Implementation sketch:**
- New module: `finance/subscriptions.py`
- Algorithm: group by merchant name; detect regularity with a rolling-window frequency check; cluster by amount (allow ±5% for fx rounding)
- Output: table of `merchant | amount | cadence | annual_cost | last_seen | status`
- Add a `finance subscriptions` CLI command

---

### 4.3 End-of-Cycle Spend Forecast  *(ROADMAP item 17 — concrete spec)*

**What it is:** Given current spend and days elapsed in the cycle, project final spend per category using a simple linear run-rate. Show actuals, projected, and budget side-by-side. Optionally run "what-if" simulations.

**Why now:** PocketSmith's forecasting is its headline feature. Monarch added AI cashflow forecasting in 2026. This is the most-requested feature type for power-user finance tools. The data is all there.

**Implementation sketch:**
- Extend `finance/spending.py` with a `forecast_to_cycle_end(txns, budget, cycle_meta)` function
- Takes current-cycle transactions + days remaining → projects each category's final spend
- Add a `finance budget forecast` subcommand
- For "what-if": accept `--adjust "Eating Out:-30%"` flags that modify the projection

**Example output:**
```
Category        Actual    Projected    Budget    Status
Groceries       $340      $510         $600      ✓ on track
Eating Out      $210      $315         $250      ⚠ over by ~$65
Transport       $80       $120         $150      ✓ on track
```

---

### 4.4 Spending Anomaly Detection

**What it is:** After each sync, flag transactions or categories that are statistically unusual — a single merchant charge that's 3× the historical average, a category that's already at 150% of the prior 3-cycle average, or a new merchant not seen before above a dollar threshold.

**Why now:** "Flag the weird charges before you do" is cited as a key differentiator in 2026 AI finance reviews. Easy to implement as a pure function over the existing data.

**Implementation sketch:**
- New module: `finance/anomalies.py`
- Per-merchant: compare current charge vs rolling mean ± 2 std dev
- Per-category: compare current-cycle-so-far vs same-day-of-cycle for prior 3 cycles
- Surface via `finance sync --check-anomalies` or as a section in `finance digest`

---

### 4.5 Savings Goal Tracker

**What it is:** Define goals (e.g. "House deposit: $60,000 by 2028-06") in a new `config/goals.json`. Track progress from net-worth snapshots. Show projected achievement date at current savings rate.

**Why now:** Goal tracking is a top-3 feature in YNAB and Monarch. With net-worth snapshots already implemented, the data is available. The only missing piece is the goals config and projection math.

**Implementation sketch:**
- New `config/goals.json`: `[{"name": "House Deposit", "target": 60000, "target_date": "2028-06-01", "account_ids": [...]}]`
- New `finance/goals.py`: load goals, compute progress from `data/raw/balances/`, project date at current savings rate
- CLI: `finance goals` shows progress bars + projected dates

---

### 4.6 Scheduled Sync + Budget Alert  *(ROADMAP item 15 — concrete spec)*

**What it is:** A lightweight daemon / cron job that runs `finance sync && finance categorize` once daily and sends a summary notification if any budget category is tracking over by more than a configurable threshold.

**Why now:** All serious finance apps have this. It turns the dashboard from something you check manually into something that tells you when to pay attention.

**Implementation sketch:**
- New CLI: `finance schedule install` — writes a launchd plist (macOS) or systemd unit (Linux) that runs `finance sync && finance categorize && finance digest` daily
- Alert channel: email via `smtplib` (no external deps), or a Slack webhook if `SLACK_WEBHOOK_URL` is set in `.env`
- Threshold config: `ALERT_OVER_BUDGET_PCT=20` in `.env` — only alert when a category is projected to exceed budget by more than 20%

---

## 5. What to Skip (for now)

**Interactive web view (item 14):** The existing `report.html` covers the read-only case well. Streamlit or FastAPI adds significant maintenance burden. Revisit after the AI digest and forecast features are shipped — those will surface whether users actually need interactivity or just better static output.

**Multi-user / partner view:** Out of scope for a local-only, single-user CLI tool. If the tool ever moves toward a hosted model, this becomes relevant.

**Debt paydown visualiser:** Dependent on Akahu exposing liability/loan data in a structured way. Check Akahu's API changelog before investing time here.

**Time-weighted return (item 18):** Worth building, but lower user impact than items 4.1–4.5 above. Defer until after the insight features land.

---

## 6. Suggested Build Order

1. **AI Weekly Digest** (4.1) — highest leverage, lowest effort; reuses existing `ai.py`
2. **End-of-Cycle Forecast** (4.3) — highest user-visible value; pure data work
3. **Subscription Detector** (4.2) — delightful, self-contained, no API calls needed
4. **Anomaly Detection** (4.4) — pairs naturally with scheduled sync
5. **Scheduled Sync + Alert** (4.6) — completes the "tells you when to look" loop
6. **Savings Goals** (4.5) — closes the gap with YNAB/Monarch's most-loved feature

---

## 7. Sources

- [Best AI Personal Finance Tools in 2026: YNAB vs Copilot vs Monarch vs Simplifi](https://www.techno-pulse.com/2026/04/best-ai-personal-finance-tools-in-2026.html)
- [5 Best Budgeting Apps for NZ in 2026 (Tested) — Steady](https://steady.nz/blog/best-budgeting-apps-nz-2026)
- [Next-Gen PFM in 2026: AI and Hyper-Personalisation — Meniga](https://www.meniga.com/resources/next-gen-personal-finance-management/)
- [AI in Personal Finance 2026: Comparing the Top Tools — Origin](https://useorigin.com/resources/blog/ai-in-personal-finance-2026-comparing-the-top-tools-and-approaches)
- [How AI is Changing Personal Finance in 2026 — Pobitro](https://www.pobitro.com/ai-personal-finance-2026/)
- [Open Banking goes live in New Zealand — Open Banking Expo](https://www.openbankingexpo.com/news/open-banking-goes-live-in-new-zealand/)
- [Open banking regulations now in force — MBIE](https://www.mbie.govt.nz/about/news/open-banking-regulations-now-in-force)
- [PocketSmith — NZ personal finance software](https://www.pocketsmith.com/global-personal-finance-software/new-zealand/)
