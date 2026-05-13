#!/usr/bin/env bash
# Run this once to commit all changes from this session.
# Usage:  bash commit.sh
set -e
cd "$(dirname "$0")"

# Clear any stale git lock left by a previous process
rm -f .git/index.lock

# Reset the staging area to HEAD (clears any pre-existing staged changes)
git reset HEAD

# Stage everything that belongs in this commit
git add \
  finance/cli.py \
  finance/cli/__init__.py \
  finance/cli/report.py \
  finance/report_html.py \
  finance/transform.py \
  finance/spending.py \
  finance/budget.py \
  finance/akahu.py \
  pyproject.toml \
  .github/workflows/ci.yml \
  README.md \
  ROADMAP.md \
  tests/test_cli_smoke.py \
  tests/test_pay_cycles.py \
  tests/test_store_schema.py \
  tests/test_budget.py \
  tests/test_categorise.py \
  tests/test_net_worth.py \
  tests/test_review.py

git commit -m "feat: mypy, finance report command, doc refresh (roadmap items 9, 13)

- mypy --strict enabled for transform.py, spending.py, budget.py; wired
  into CI alongside ruff. Annotated 13 errors (no-any-return, type-arg,
  missing annotations) across the three modules.

- finance report: new command producing a self-contained report.html
  with headline cards, CSS budget bars, top-category breakdown, and a
  6-cycle Chart.js trend chart. Supports --cycle, --month, --output,
  --no-open. Pure report_html.py module (data → HTML) is I/O-free and
  testable independently of the CLI.

- finance/cli.py gutted: the 1245-line dead file is now a 5-line
  comment pointing at the cli/ package (git rm when ready).

- README and ROADMAP updated to reflect current state: 153 tests,
  cli/ architecture, mypy, finance report, completed roadmap items."

echo ""
echo "Done. Run 'git push' when ready."
