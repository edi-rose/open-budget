"""Pure HTML report generator.

Takes pre-computed data dicts and returns a self-contained HTML string.
No I/O. No side effects. Tested independently of the CLI.

The returned HTML embeds Chart.js from CDN for the trend chart and uses
plain CSS for budget bars — the only external resource is the Chart.js
script tag, so the report works by opening the file in any browser.
"""

from __future__ import annotations

import json
from typing import Any

# ---------------------------------------------------------------------------
# Palette & helpers
# ---------------------------------------------------------------------------

_CAT_COLOURS = [
    "#6366f1", "#f59e0b", "#10b981", "#ef4444", "#3b82f6",
    "#8b5cf6", "#ec4899", "#14b8a6", "#f97316", "#84cc16",
]


def _colour(idx: int) -> str:
    return _CAT_COLOURS[idx % len(_CAT_COLOURS)]


def _fmt(amount: float) -> str:
    return f"${amount:,.2f}"


def _pct_bar(pct: float, over: bool, on_track: bool) -> str:
    """CSS-only horizontal progress bar."""
    width = min(pct, 100)
    colour = "#ef4444" if over else ("#f59e0b" if on_track else "#6366f1")
    return (
        f'<div class="bar-track">'
        f'<div class="bar-fill" style="width:{width:.1f}%;background:{colour}"></div>'
        f'</div>'
    )


# ---------------------------------------------------------------------------
# Section builders
# ---------------------------------------------------------------------------


def _income_payments_html(income_txns: list[dict[str, Any]]) -> str:
    """Render a compact list of individual income payments for the income card."""
    if not income_txns:
        return ""
    rows = ""
    for p in income_txns:
        rows += (
            f'<div class="income-payment">'
            f'<span class="income-date">{p["date"]}</span>'
            f'<span class="income-source">{p["source"]}</span>'
            f'<span class="income-amt">{_fmt(p["amount"])}</span>'
            f'</div>'
        )
    return f'<div class="income-payments">{rows}</div>'


def _cards_html(summary: dict[str, Any], progress: dict[str, Any]) -> str:
    t = summary["totals"]
    net_colour = "#10b981" if t["net"] >= 0 else "#ef4444"
    days_left = progress["days_in_period"] - progress["days_elapsed"]
    income_breakdown = _income_payments_html(summary.get("income_txns", []))
    return f"""
    <div class="cards">
      <div class="card">
        <div class="card-label">Spent</div>
        <div class="card-value">{_fmt(t['spend_total'])}</div>
        <div class="card-sub">{t['spend_count']} transactions</div>
      </div>
      <div class="card income-card">
        <div class="card-label">Income</div>
        <div class="card-value">{_fmt(t['income_total'])}</div>
        {income_breakdown}
      </div>
      <div class="card">
        <div class="card-label">Net</div>
        <div class="card-value" style="color:{net_colour}">{_fmt(t['net'])}</div>
        <div class="card-sub">&nbsp;</div>
      </div>
      <div class="card">
        <div class="card-label">Cycle progress</div>
        <div class="card-value">{progress['pct_elapsed']}%</div>
        <div class="card-sub">day {progress['days_elapsed']} of {progress['days_in_period']} &nbsp;·&nbsp; {days_left}d left</div>
      </div>
    </div>"""


def _budget_html(budget_rows: list[Any], pct_elapsed: float) -> str:
    if not budget_rows:
        return '<p class="empty">No budgets configured — edit <code>config/budgets.json</code>.</p>'

    rows_html = ""
    for r in budget_rows:
        over = r.budget > 0 and r.pct_used > 100
        on_track = r.budget > 0 and r.pct_used > pct_elapsed + 10
        bar = _pct_bar(r.pct_used, over, on_track)
        pct_label = f"{r.pct_used:.0f}%" if r.budget > 0 else "—"
        remaining_label = _fmt(r.remaining) if r.budget > 0 else "unbudgeted"
        rows_html += f"""
        <tr>
          <td class="cat-name">{r.category}</td>
          <td class="money">{_fmt(r.spent)}</td>
          <td class="money muted">{_fmt(r.budget) if r.budget > 0 else '—'}</td>
          <td class="bar-cell">{bar}</td>
          <td class="pct">{pct_label}</td>
          <td class="money {'over' if over else ''}">{remaining_label}</td>
        </tr>"""

    return f"""
    <table class="budget-table">
      <thead>
        <tr>
          <th>Category</th><th>Spent</th><th>Budget</th>
          <th class="bar-cell">Progress</th><th>%</th><th>Remaining</th>
        </tr>
      </thead>
      <tbody>{rows_html}
      </tbody>
    </table>"""


def _top_cats_html(by_category: list[dict[str, Any]]) -> str:
    if not by_category:
        return '<p class="empty">No spending data.</p>'

    total = sum(r["total"] for r in by_category) or 1.0
    rows_html = ""
    for i, r in enumerate(by_category[:12]):
        pct = r["total"] / total * 100
        colour = _colour(i)
        rows_html += f"""
        <tr>
          <td><span class="dot" style="background:{colour}"></span>{r['category']}</td>
          <td class="money">{_fmt(r['total'])}</td>
          <td class="pct">{pct:.1f}%</td>
          <td class="bar-cell">
            <div class="bar-track">
              <div class="bar-fill" style="width:{pct:.1f}%;background:{colour}"></div>
            </div>
          </td>
        </tr>"""

    return f"""
    <table class="budget-table">
      <thead><tr><th>Category</th><th>Spent</th><th>%</th><th class="bar-cell"></th></tr></thead>
      <tbody>{rows_html}</tbody>
    </table>"""


def _trend_html(trend: dict[str, Any]) -> str:
    periods = trend.get("periods", [])
    rows = trend.get("rows", [])
    if not periods or not rows:
        return '<p class="empty">Not enough data for a trend (need at least 2 cycles).</p>'

    # Build Chart.js datasets — top 6 categories by total spend across window
    datasets = []
    for i, row in enumerate(rows[:6]):
        data = [round(row.get(p, 0.0), 2) for p in periods]
        colour = _colour(i)
        datasets.append({
            "label": row["category"],
            "data": data,
            "borderColor": colour,
            "backgroundColor": colour + "22",
            "tension": 0.3,
            "fill": False,
            "pointRadius": 4,
        })

    chart_data = json.dumps({"labels": periods, "datasets": datasets})
    return f"""
    <div class="chart-wrap">
      <canvas id="trendChart"></canvas>
    </div>
    <script>
    (function() {{
      var ctx = document.getElementById('trendChart').getContext('2d');
      new Chart(ctx, {{
        type: 'line',
        data: {chart_data},
        options: {{
          responsive: true,
          maintainAspectRatio: true,
          plugins: {{
            legend: {{ position: 'bottom' }},
            tooltip: {{
              callbacks: {{
                label: function(ctx) {{
                  return ctx.dataset.label + ': $' + ctx.parsed.y.toLocaleString('en-NZ', {{minimumFractionDigits:2}});
                }}
              }}
            }}
          }},
          scales: {{
            y: {{
              beginAtZero: true,
              ticks: {{
                callback: function(v) {{ return '$' + v.toLocaleString(); }}
              }}
            }}
          }}
        }}
      }});
    }})();
    </script>"""

def _forecast_html(forecast: dict[str, Any]) -> str:
    """Render net worth projection chart + savings-rate summary card.

    ``forecast`` shape::

        {
            "savings_rate": {avg_income, avg_spend, avg_net, cycles_used},
            "milestones":   [{year, conservative, moderate, aggressive}, ...],
            "scenarios":    {scenario: [{month, net_worth}, ...]},
        }
    """
    savings = forecast.get("savings_rate", {})
    milestones = forecast.get("milestones", [])
    scenarios_data = forecast.get("scenarios", {})

    if not milestones:
        return '<p class="empty">Not enough data for a projection (need balance snapshots + transactions).</p>'

    # ---- savings summary card -----------------------------------------------
    avg_net = savings.get("avg_net", 0)
    net_colour = "#10b981" if avg_net >= 0 else "#ef4444"
    cycles_used = savings.get("cycles_used", "?")
    savings_html = f"""
    <div class="cards">
      <div class="card">
        <div class="card-label">Avg income / cycle</div>
        <div class="card-value">{_fmt(savings.get('avg_income', 0))}</div>
        <div class="card-sub">{cycles_used} cycles averaged</div>
      </div>
      <div class="card">
        <div class="card-label">Avg spend / cycle</div>
        <div class="card-value">{_fmt(savings.get('avg_spend', 0))}</div>
        <div class="card-sub">&nbsp;</div>
      </div>
      <div class="card">
        <div class="card-label">Net savings / cycle</div>
        <div class="card-value" style="color:{net_colour}">{_fmt(avg_net)}</div>
        <div class="card-sub">&nbsp;</div>
      </div>
    </div>"""

    # ---- milestone table ----------------------------------------------------
    milestone_rows = ""
    for r in milestones:
        milestone_rows += f"""
        <tr>
          <td class="cat-name">{r['year']}y</td>
          <td class="money" style="color:#f59e0b">{_fmt(r.get('conservative', 0))}</td>
          <td class="money" style="color:#6366f1">{_fmt(r.get('moderate', 0))}</td>
          <td class="money" style="color:#10b981">{_fmt(r.get('aggressive', 0))}</td>
        </tr>"""

    milestone_html = f"""
    <table class="budget-table" style="margin-top:1rem">
      <thead><tr>
        <th>Year</th>
        <th style="color:#f59e0b">Conservative</th>
        <th style="color:#6366f1">Moderate</th>
        <th style="color:#10b981">Aggressive</th>
      </tr></thead>
      <tbody>{milestone_rows}</tbody>
    </table>"""

    # ---- Chart.js line chart ------------------------------------------------
    datasets = []
    palette = {
        "conservative": ("#f59e0b", "Conservative"),
        "moderate":     ("#6366f1", "Moderate"),
        "aggressive":   ("#10b981", "Aggressive"),
    }
    labels: list[str] = []
    for scenario, (colour, label) in palette.items():
        pts = scenarios_data.get(scenario, [])
        if not pts:
            continue
        if not labels:
            labels = [f"Yr {p['month'] // 12}" for p in pts]
        datasets.append({
            "label": label,
            "data": [p["net_worth"] for p in pts],
            "borderColor": colour,
            "backgroundColor": colour + "22",
            "tension": 0.3,
            "fill": False,
            "pointRadius": 3,
        })

    chart_data = json.dumps({"labels": labels, "datasets": datasets})
    chart_html = f"""
    <div class="chart-wrap" style="margin-top:1.5rem;max-height:420px">
      <canvas id="forecastChart"></canvas>
    </div>
    <script>
    (function() {{
      var ctx = document.getElementById('forecastChart').getContext('2d');
      new Chart(ctx, {{
        type: 'line',
        data: {chart_data},
        options: {{
          responsive: true,
          maintainAspectRatio: true,
          plugins: {{
            legend: {{ position: 'bottom' }},
            tooltip: {{
              callbacks: {{
                label: function(ctx) {{
                  return ctx.dataset.label + ': ' +
                    ctx.parsed.y.toLocaleString('en-NZ', {{style:'currency', currency:'NZD', maximumFractionDigits:0}});
                }}
              }}
            }}
          }},
          scales: {{
            y: {{
              beginAtZero: false,
              ticks: {{
                callback: function(v) {{
                  if (v >= 1000000) return '$' + (v/1000000).toFixed(1) + 'M';
                  return '$' + (v/1000).toFixed(0) + 'k';
                }}
              }}
            }}
          }}
        }}
      }});
    }})();
    </script>"""

    return savings_html + chart_html + milestone_html



def _goals_html(goal_statuses: list[Any], snapshots: list[dict[str, Any]]) -> str:
    """Render savings goals as a priority-ordered waterfall table.

    Accepts a list of GoalStatus objects (from finance.goals) and the raw
    balance snapshots (needed for chained projected completion).
    """
    if not goal_statuses:
        return '<p class="empty">No goals configured — edit <code>config/goals.json</code>.</p>'

    from .goals import waterfall_projected_completions
    projections = waterfall_projected_completions(goal_statuses, snapshots)

    rows_html = ""
    for i, s in enumerate(goal_statuses):
        pct = s.pct
        width = min(pct, 100)

        if s.complete:
            colour = "#10b981"      # green — done
            status_badge = '<span style="color:#10b981;font-weight:600">✓ done</span>'
        elif s.waiting:
            colour = "#475569"      # slate — waiting
            status_badge = '<span style="color:#475569">waiting</span>'
        else:
            colour = "#6366f1"      # indigo — active
            status_badge = '<span style="color:#6366f1;font-weight:600">● active</span>'

        bar = (
            f'<div class="bar-track" style="width:160px">'
            f'<div class="bar-fill" style="width:{width:.1f}%;background:{colour}"></div>'
            f'</div>'
        )

        deadline_str = s.goal.deadline.isoformat() if s.goal.deadline else "—"
        as_of_str = s.as_of.isoformat() if s.as_of else "—"

        proj = projections.get(s.goal.name)
        if s.complete:
            proj_str = '<span style="color:#10b981">done ✓</span>'
        elif proj:
            proj_str = proj.strftime("%Y-%m")
        else:
            proj_str = "—"

        rate = s.monthly_rate_needed()
        rate_str = _fmt(rate) + "/mo" if rate else "—"

        notes_str = f'<span class="muted" style="font-size:.8rem">{s.goal.notes}</span>' if s.goal.notes else ""
        acct_str = f'<span class="muted" style="font-size:.8rem">{s.goal.account_display()}</span>'
        name_cell = f"<strong>{s.goal.name}</strong><br>{acct_str}"
        if notes_str:
            name_cell += f"<br>{notes_str}"

        priority_str = f'<span class="muted">#{i + 1}</span>'

        rows_html += f"""
        <tr>
          <td class="pct">{priority_str}</td>
          <td class="cat-name">{name_cell}</td>
          <td>{status_badge}</td>
          <td class="money">{_fmt(s.current)}</td>
          <td class="money muted">{_fmt(s.goal.target)}</td>
          <td class="bar-cell" style="width:180px">{bar}</td>
          <td class="pct" style="color:{colour};font-weight:600">{pct:.0f}%</td>
          <td class="money muted">{deadline_str}</td>
          <td class="money">{rate_str}</td>
          <td class="money muted">{proj_str}</td>
          <td class="money muted" style="font-size:.8rem">{as_of_str}</td>
        </tr>"""

    return f"""
    <p class="meta" style="margin-bottom:.5rem">
      List order = priority — when goals share an account, the top goal is funded first
      and surplus flows down.
    </p>
    <table class="budget-table">
      <thead>
        <tr>
          <th>#</th><th>Goal</th><th>Status</th><th>Saved</th><th>Target</th>
          <th class="bar-cell">Progress</th><th>%</th>
          <th>Deadline</th><th>Needed/mo</th><th>Projected</th><th>As of</th>
        </tr>
      </thead>
      <tbody>{rows_html}
      </tbody>
    </table>"""


def _bucket_goals_html(bucket_goal_statuses: list[dict[str, Any]]) -> str:
    """Render bucket-based savings goals as a progress table.

    Accepts a list of dicts returned by ``savings.bucket_progress``::

        {
            "bucket_id": str,
            "name":      str,
            "target":    float | None,
            "deadline":  str | None,          # ISO date string
            "current":   float,
            "as_of":     str | None,
            "pct":       float,
            "remaining": float,
            "complete":  bool,
            "cadence":   float | None,
            "projected_completion": str | None,
        }
    """
    if not bucket_goal_statuses:
        return (
            '<p class="empty">No bucket goals configured — '
            'add a <code>target</code> to a bucket in <code>config/buckets.json</code>.</p>'
        )

    rows_html = ""
    for i, s in enumerate(bucket_goal_statuses):
        pct = s.get("pct", 0.0)
        width = min(pct, 100)
        complete = s.get("complete", False)

        if complete:
            colour = "#10b981"
            status_badge = '<span style="color:#10b981;font-weight:600">✓ done</span>'
        else:
            colour = "#6366f1"
            status_badge = '<span style="color:#6366f1;font-weight:600">● active</span>'

        bar = (
            f'<div class="bar-track" style="width:160px">'
            f'<div class="bar-fill" style="width:{width:.1f}%;background:{colour}"></div>'
            f'</div>'
        )

        deadline_str = s.get("deadline") or "—"
        as_of_str = s.get("as_of") or "—"

        proj = s.get("projected_completion")
        if complete:
            proj_str = '<span style="color:#10b981">done ✓</span>'
        elif proj:
            proj_str = proj[:7]  # YYYY-MM
        else:
            proj_str = "—"

        cadence = s.get("cadence")
        remaining = s.get("remaining", 0.0)
        if cadence and cadence > 0 and remaining > 0:
            rate_str = _fmt(cadence) + "/mo"
        else:
            rate_str = "—"

        name_cell = f"<strong>{s.get('name', s.get('bucket_id', ''))}</strong>"
        priority_str = f'<span class="muted">#{i + 1}</span>'
        target = s.get("target") or 0.0
        current = s.get("current", 0.0)

        rows_html += f"""
        <tr>
          <td class="pct">{priority_str}</td>
          <td class="cat-name">{name_cell}</td>
          <td>{status_badge}</td>
          <td class="money">{_fmt(current)}</td>
          <td class="money muted">{_fmt(target)}</td>
          <td class="bar-cell" style="width:180px">{bar}</td>
          <td class="pct" style="color:{colour};font-weight:600">{pct:.0f}%</td>
          <td class="money muted">{deadline_str}</td>
          <td class="money">{rate_str}</td>
          <td class="money muted">{proj_str}</td>
          <td class="money muted" style="font-size:.8rem">{as_of_str}</td>
        </tr>"""

    return f"""
    <table class="budget-table">
      <thead>
        <tr>
          <th>#</th><th>Bucket / Goal</th><th>Status</th><th>Saved</th><th>Target</th>
          <th class="bar-cell">Progress</th><th>%</th>
          <th>Deadline</th><th>Cadence/mo</th><th>Projected</th><th>As of</th>
        </tr>
      </thead>
      <tbody>{rows_html}
      </tbody>
    </table>"""


def _reconcile_html(reconcile_rows: list[dict[str, Any]], period_label: str = "") -> str:
    """Render savings reconciliation as a compact table.

    Each row is a dict from ``savings.reconcile_with_snapshots``::

        {
            "bucket_name":      str,
            "snapshot_start":   float | None,
            "snapshot_end":     float | None,
            "snapshot_delta":   float | None,
            "tracked_inflows":  float,
            "gap":              float | None,
            "gap_note":         str,
        }
    """
    if not reconcile_rows:
        return '<p class="empty">No snapshot data available for reconciliation this cycle.</p>'

    rows_html = ""
    for r in reconcile_rows:
        gap = r.get("gap")
        delta = r.get("snapshot_delta")
        tracked = r.get("tracked_inflows", 0.0)

        if gap is None:
            status = "?"
            colour = "#94a3b8"
        elif abs(gap) < 0.50:
            status = "✓"
            colour = "#10b981"
        elif gap > 0:
            status = "▲"
            colour = "#f59e0b"  # amber — untracked gain (market growth likely)
        else:
            status = "⚠"
            colour = "#ef4444"

        delta_str = _fmt(delta) if delta is not None else "—"
        tracked_str = _fmt(tracked)
        gap_str = _fmt(gap) if gap is not None else "—"
        note = r.get("gap_note", "")

        rows_html += f"""
        <tr>
          <td style="color:{colour};font-weight:600;text-align:center">{status}</td>
          <td class="cat-name"><strong>{r.get('bucket_name', r.get('bucket_id', ''))}</strong></td>
          <td class="money">{_fmt(float(r['snapshot_start'])) if r.get('snapshot_start') is not None else '—'}</td>
          <td class="money">{_fmt(float(r['snapshot_end'])) if r.get('snapshot_end') is not None else '—'}</td>
          <td class="money">{delta_str}</td>
          <td class="money">{tracked_str}</td>
          <td class="money" style="color:{colour}">{gap_str}</td>
          <td class="muted" style="font-size:.8rem">{note}</td>
        </tr>"""

    return f"""
    <p class="meta" style="margin-bottom:.5rem">
      Snapshot delta = balance growth this cycle (contributions + market returns).
      Gap = delta − tracked inflows. Small gaps are normal (interest, market moves).
    </p>
    <table class="budget-table">
      <thead>
        <tr>
          <th></th><th>Bucket</th><th>Start</th><th>End</th>
          <th>Delta</th><th>Tracked</th><th>Gap</th><th>Note</th>
        </tr>
      </thead>
      <tbody>{rows_html}
      </tbody>
    </table>"""


def _debts_html(debt_summary: dict[str, Any]) -> str:
    """Render the debt section of the report.

    When no debts are configured, returns a polite placeholder card that links
    to config/debts.json rather than a broken section.
    """
    if not debt_summary.get("has_debts"):
        return (
            '<div class="card" style="text-align:center;color:#64748b;padding:1.5rem">'
            'No debts configured — edit <code>config/debts.json</code> to add your first debt.'
            '</div>'
        )

    rows = debt_summary.get("debts", [])

    # ── Summary cards ─────────────────────────────────────────────────────
    total = debt_summary["total_owed"]
    wavg = debt_summary["weighted_avg_rate"] * 100
    min_pay = debt_summary["total_min_payments"]
    paid = debt_summary["total_paid_cycle"]

    cards_html = f"""
    <div class="cards" style="margin-bottom:1.5rem">
      <div class="card"><div class="card-label">Total Owed</div>
        <div class="card-value" style="color:#ef4444">{_fmt(total)}</div></div>
      <div class="card"><div class="card-label">Weighted Avg Rate</div>
        <div class="card-value">{wavg:.2f}%</div></div>
      <div class="card"><div class="card-label">Min Payments</div>
        <div class="card-value">{_fmt(min_pay)}<span style="font-size:.75rem;color:#94a3b8">/mo</span></div></div>
      <div class="card"><div class="card-label">Paid This Cycle</div>
        <div class="card-value" style="color:#10b981">{_fmt(paid)}</div></div>
    </div>"""

    # ── Per-debt table ────────────────────────────────────────────────────
    rows_html = ""
    max_balance = max((r["balance"] for r in rows), default=1.0)
    for d in rows:
        balance = d["balance"]
        bar_width = round(balance / max_balance * 160, 1) if max_balance > 0 else 0
        bar_html = (
            f'<div class="bar-track" style="width:160px">'
            f'<div class="bar-fill" style="width:{bar_width}px;background:#ef4444"></div>'
            f'</div>'
        )
        rate_str = f"{d['rate'] * 100:.2f}%"
        payoff_str = d["payoff_date"] or '<span style="color:#ef4444">never</span>'
        auto = d.get("auto_deducted", False)
        paid_str = (
            '<span class="muted">auto (PAYE)</span>' if auto
            else _fmt(d.get("paid_this_cycle", 0.0))
        )
        lender_str = d.get("lender") or "—"
        type_str = d["type"].replace("_", " ").title()
        notes_str = (
            f'<br><span class="muted" style="font-size:.8rem">{d["notes"]}</span>'
            if d.get("notes") else ""
        )
        name_cell = f"<strong>{d['name']}</strong><br><span class='muted' style='font-size:.8rem'>{type_str}</span>{notes_str}"

        rows_html += f"""
        <tr>
          <td class="cat-name">{name_cell}</td>
          <td class="muted">{lender_str}</td>
          <td class="money" style="color:#ef4444">{_fmt(balance)}</td>
          <td class="bar-cell">{bar_html}</td>
          <td class="pct">{rate_str}</td>
          <td class="money muted">{_fmt(d['monthly_payment'])}/mo</td>
          <td class="money">{paid_str}</td>
          <td class="money muted">{payoff_str}</td>
        </tr>"""

    table_html = f"""
    <table class="budget-table">
      <thead>
        <tr>
          <th>Debt</th><th>Lender</th><th>Balance</th><th class="bar-cell">Size</th>
          <th>Rate</th><th>Min Payment</th><th>Paid Cycle</th><th>Projected Payoff</th>
        </tr>
      </thead>
      <tbody>{rows_html}
      </tbody>
    </table>"""

    # ── Payoff curve chart (Chart.js) ─────────────────────────────────────
    # Show 30-year monthly projection per debt
    chart_html = ""
    if rows:
        from .debt import amortise, debt_paydown_schedule, load_debts

        # Build datasets — one line per debt, plus total
        debts_list = load_debts()
        if debts_list:
            months = 360  # 30 years

            datasets = []
            colours = _CAT_COLOURS[:len(debts_list)]
            for i, d in enumerate(debts_list):
                b = d.balance
                sched = amortise(b, d.rate, d.monthly_payment, months)
                # Sample every 12 months for a cleaner chart
                sampled = [sched[m] for m in range(0, months + 1, 12)]
                colour = colours[i % len(colours)]
                datasets.append({
                    "label": d.name,
                    "data": sampled,
                    "borderColor": colour,
                    "backgroundColor": colour + "33",
                    "fill": False,
                    "tension": 0.3,
                    "pointRadius": 2,
                })

            # Total line
            total_schedule = debt_paydown_schedule(debts_list, months)
            total_sampled = [total_schedule[m] for m in range(0, months + 1, 12)]
            datasets.append({
                "label": "Total",
                "data": total_sampled,
                "borderColor": "#ef4444",
                "backgroundColor": "#ef444433",
                "fill": True,
                "tension": 0.3,
                "borderWidth": 2,
                "pointRadius": 2,
            })

            year_labels = [f"{m // 12}yr" for m in range(0, months + 1, 12)]
            datasets_json = json.dumps(datasets)
            year_labels_json = json.dumps(year_labels)

            chart_html = f"""
    <div style="margin-top:1.5rem;max-width:100%;height:280px">
      <canvas id="debtChart"></canvas>
    </div>
    <script>
    (function(){{
      var ctx = document.getElementById('debtChart').getContext('2d');
      new Chart(ctx, {{
        type: 'line',
        data: {{
          labels: {year_labels_json},
          datasets: {datasets_json}
        }},
        options: {{
          responsive: true, maintainAspectRatio: false,
          plugins: {{
            legend: {{ labels: {{ color: '#94a3b8', boxWidth: 12 }} }},
            title: {{ display: true, text: 'Projected debt payoff (30 years)',
                      color: '#94a3b8', font: {{ size: 13 }} }}
          }},
          scales: {{
            x: {{ ticks: {{ color: '#64748b' }}, grid: {{ color: '#1e293b' }} }},
            y: {{
              ticks: {{ color: '#64748b',
                        callback: function(v) {{ return '$' + v.toLocaleString(); }} }},
              grid: {{ color: '#1e293b' }}
            }}
          }}
        }}
      }});
    }})();
    </script>"""

    return cards_html + table_html + chart_html


def build_report(
    *,
    period_label: str,
    generated_at: str,
    summary: dict[str, Any],
    progress: dict[str, Any],
    budget_rows: list[Any],
    trend: dict[str, Any],
    forecast: dict[str, Any] | None = None,
    goal_statuses: list[Any] | None = None,
    goal_snapshots: list[dict[str, Any]] | None = None,
    debt_summary_data: dict[str, Any] | None = None,
    bucket_goal_statuses: list[dict[str, Any]] | None = None,
    reconcile_rows: list[dict[str, Any]] | None = None,
) -> str:
    """Return a self-contained HTML string for the finance report.

    All arguments are plain Python data — no I/O happens here.
    ``forecast`` is optional; if omitted the projection section is skipped.

    ``bucket_goal_statuses`` (preferred) — list of dicts from
    ``savings.bucket_progress`` for buckets that have a target.  When
    provided this takes precedence over the legacy ``goal_statuses`` path.

    ``reconcile_rows`` — list of dicts from ``savings.reconcile_with_snapshots``
    (one per bucket).  When provided a reconciliation section is appended
    after the goals section.
    """
    cards = _cards_html(summary, progress)
    budget_section = _budget_html(budget_rows, progress["pct_elapsed"])
    top_cats = _top_cats_html(summary.get("by_category", []))
    trend_section = _trend_html(trend)
    forecast_section = _forecast_html(forecast) if forecast else ""
    forecast_heading = "<h2>Net worth projection</h2><section>" + forecast_section + "</section>" if forecast else ""

    # Goals section — bucket-based (preferred) or legacy goals.json fallback
    goals_section = ""
    if bucket_goal_statuses is not None:
        # Phase 3.4+: bucket progress is the authoritative source
        goals_html = _bucket_goals_html(bucket_goal_statuses)
        goals_section = f"\n  <h2>Savings Goals</h2>\n  <section>{goals_html}</section>"
    elif goal_statuses:
        # Legacy: GoalStatus objects from goals.json (kept for backward compat)
        goals_html = _goals_html(goal_statuses, goal_snapshots or [])
        goals_section = f"\n  <h2>Savings Goals</h2>\n  <section>{goals_html}</section>"

    # Reconciliation section — shown when snapshot data is available
    reconcile_section = ""
    if reconcile_rows is not None:
        reconcile_section = (
            f"\n  <h2>Savings reconciliation</h2>\n"
            f"  <section>{_reconcile_html(reconcile_rows, period_label)}</section>"
        )

    # Debt section — always rendered (shows placeholder when no debts configured)
    _ds = debt_summary_data or {"has_debts": False}
    debt_section = f"\n  <h2>Debt</h2>\n  <section>{_debts_html(_ds)}</section>"

    window = f"{progress['start']} → {progress['end']}"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>Finance Report — {period_label}</title>
  <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.3/dist/chart.umd.min.js"></script>
  <style>
    *, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background: #0f172a; color: #e2e8f0;
      padding: 2rem 1.5rem; max-width: 1100px; margin: 0 auto;
    }}
    h1 {{ font-size: 1.6rem; font-weight: 700; color: #f8fafc; }}
    h2 {{ font-size: 1.1rem; font-weight: 600; color: #94a3b8;
          text-transform: uppercase; letter-spacing: .06em;
          margin: 2rem 0 .75rem; }}
    .meta {{ color: #64748b; font-size: .85rem; margin-top: .25rem; }}
    /* Cards */
    .cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(180px,1fr));
              gap: 1rem; margin-top: 1.5rem; }}
    .card {{ background: #1e293b; border-radius: 10px; padding: 1.2rem 1.4rem; }}
    .card-label {{ font-size: .75rem; text-transform: uppercase; letter-spacing: .06em;
                   color: #64748b; margin-bottom: .4rem; }}
    .card-value {{ font-size: 1.7rem; font-weight: 700; color: #f8fafc; }}
    .card-sub {{ font-size: .8rem; color: #475569; margin-top: .3rem; }}
    /* Income card payment breakdown */
    .income-payments {{ margin-top: .6rem; border-top: 1px solid #334155; padding-top: .5rem; }}
    .income-payment {{ display: flex; gap: .5rem; align-items: baseline;
                       font-size: .78rem; padding: .18rem 0; }}
    .income-date {{ color: #64748b; min-width: 5.5rem; flex-shrink: 0; }}
    .income-source {{ color: #94a3b8; flex: 1; white-space: nowrap;
                      overflow: hidden; text-overflow: ellipsis; }}
    .income-amt {{ color: #10b981; font-weight: 600; white-space: nowrap;
                   margin-left: auto; padding-left: .5rem; }}
    /* Tables */
    .budget-table {{ width: 100%; border-collapse: collapse; font-size: .9rem; }}
    .budget-table th {{
      text-align: left; font-weight: 600; color: #64748b;
      padding: .5rem .75rem; border-bottom: 1px solid #1e293b;
    }}
    .budget-table td {{ padding: .55rem .75rem; border-bottom: 1px solid #1e293b22; }}
    .cat-name {{ max-width: 200px; }}
    .money {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
    .muted {{ color: #64748b; }}
    .pct {{ text-align: right; color: #94a3b8; width: 52px; }}
    .over {{ color: #ef4444; font-weight: 600; }}
    /* Bars */
    .bar-cell {{ width: 140px; padding-left: 1rem; }}
    .bar-track {{
      height: 8px; background: #1e293b; border-radius: 4px; overflow: hidden;
    }}
    .bar-fill {{ height: 100%; border-radius: 4px; transition: width .3s; }}
    /* Dot */
    .dot {{ display: inline-block; width: 10px; height: 10px; border-radius: 50%;
            margin-right: .5rem; vertical-align: middle; }}
    /* Chart */
    .chart-wrap {{ background: #1e293b; border-radius: 10px; padding: 1.5rem; max-height: 380px; }}
    .empty {{ color: #475569; font-style: italic; padding: .5rem 0; }}
    section {{ margin-top: .5rem; }}
    @media (max-width: 600px) {{
      .bar-cell {{ display: none; }}
      .card-value {{ font-size: 1.3rem; }}
    }}
  </style>
</head>
<body>
  <h1>Finance Report — {period_label}</h1>
  <p class="meta">Window: {window} &nbsp;·&nbsp; Generated: {generated_at}</p>

  {cards}

  <h2>Budget</h2>
  <section>{budget_section}</section>
  {goals_section}
  {reconcile_section}
  {debt_section}

  <h2>Top categories this cycle</h2>
  <section>{top_cats}</section>

  <h2>6-cycle spend trend</h2>
  <section>{trend_section}</section>

  {forecast_heading}

</body>
</html>"""
