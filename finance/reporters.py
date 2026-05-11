"""CLI table rendering helpers using `rich`.

Every analysis function returns plain lists/dicts; the renderers here
turn them into terminal output. Kept thin so future formats (JSON,
markdown) are easy to add without touching analysis logic.

Output-mode control
-------------------
The active output format is set globally by the CLI's ``main()`` via
``set_format()``.  Commands call ``render_table`` / ``print_kv`` as
normal; the format is applied transparently.

Supported formats:  "table" (default rich table), "json", "csv".
"""

from __future__ import annotations

import csv
import json
import re
import sys
from collections.abc import Iterable, Sequence
from typing import Any

from rich.console import Console
from rich.table import Table

console = Console()

# ---------------------------------------------------------------------------
# Global output-mode state (set by main() from --format / --quiet / --no-color)
# ---------------------------------------------------------------------------

_output_format: str = "table"   # "table" | "json" | "csv"
_quiet: bool = False


def set_format(fmt: str) -> None:
    """Set the active output format.  Called once by main() before dispatch."""
    global _output_format
    _output_format = fmt


def set_quiet(quiet: bool) -> None:
    """Suppress section headers and decorative lines when True."""
    global _quiet
    _quiet = quiet


# ---------------------------------------------------------------------------
# Money formatting
# ---------------------------------------------------------------------------


def fmt_money(amount: float, *, currency: str = "$") -> str:
    """Format a money amount as $1,234.56 / -$1,234.56."""
    sign = "-" if amount < 0 else ""
    return f"{sign}{currency}{abs(amount):,.2f}"


def fmt_signed(amount: float) -> str:
    """For deltas / spend-as-positive views; preserves sign explicitly."""
    return f"{'-' if amount < 0 else ''}${abs(amount):,.2f}"


# ---------------------------------------------------------------------------
# Rich-markup stripping (for machine-readable formats)
# ---------------------------------------------------------------------------

_RICH_TAG_RE = re.compile(r"\[/?[a-zA-Z0-9_ #:,\[\]]+\]")


def _strip_markup(text: str) -> str:
    """Remove Rich markup tags from a string so JSON/CSV output is clean."""
    return _RICH_TAG_RE.sub("", text)


# ---------------------------------------------------------------------------
# Table rendering (format-aware)
# ---------------------------------------------------------------------------


def render_table(
    title: str | None,
    columns: Sequence[str],
    rows: Iterable[Sequence[Any]],
    *,
    column_styles: dict[str, str] | None = None,
    footer: Sequence[Any] | None = None,
) -> None:
    rows = list(rows)

    if _output_format == "json":
        _render_table_json(title, columns, rows, footer=footer)
    elif _output_format == "csv":
        _render_table_csv(columns, rows, footer=footer)
    else:
        _render_table_rich(title, columns, rows, column_styles=column_styles, footer=footer)


def _render_table_rich(
    title: str | None,
    columns: Sequence[str],
    rows: list[Sequence[Any]],
    *,
    column_styles: dict[str, str] | None = None,
    footer: Sequence[Any] | None = None,
) -> None:
    table = Table(title=title, show_lines=False, header_style="bold cyan")
    column_styles = column_styles or {}
    for col in columns:
        table.add_column(col, style=column_styles.get(col, ""))
    for row in rows:
        table.add_row(*[str(c) for c in row])
    if footer is not None:
        table.add_row(*[f"[bold]{c}[/bold]" for c in footer])
    console.print(table)


def _render_table_json(
    title: str | None,
    columns: Sequence[str],
    rows: list[Sequence[Any]],
    *,
    footer: Sequence[Any] | None = None,
) -> None:
    data: dict[str, Any] = {}
    if title and not _quiet:
        data["title"] = _strip_markup(title)
    data["columns"] = list(columns)
    data["rows"] = [
        {col: _strip_markup(str(cell)) for col, cell in zip(columns, row)}
        for row in rows
    ]
    if footer is not None:
        data["footer"] = {col: _strip_markup(str(cell)) for col, cell in zip(columns, footer)}
    sys.stdout.write(json.dumps(data, ensure_ascii=False) + "\n")


def _render_table_csv(
    columns: Sequence[str],
    rows: list[Sequence[Any]],
    *,
    footer: Sequence[Any] | None = None,
) -> None:
    writer = csv.writer(sys.stdout)
    writer.writerow(columns)
    for row in rows:
        writer.writerow([_strip_markup(str(c)) for c in row])
    if footer is not None:
        writer.writerow([_strip_markup(str(c)) for c in footer])


# ---------------------------------------------------------------------------
# Key-value summary block (format-aware)
# ---------------------------------------------------------------------------


def print_kv(title: str, items: dict[str, Any]) -> None:
    """Render a small key/value summary block."""
    if _output_format == "json":
        data: dict[str, Any] = {}
        if not _quiet:
            data["title"] = _strip_markup(title)
        data["data"] = {k: _strip_markup(str(v)) for k, v in items.items()}
        sys.stdout.write(json.dumps(data, ensure_ascii=False) + "\n")
    elif _output_format == "csv":
        writer = csv.writer(sys.stdout)
        if not _quiet:
            writer.writerow(["key", "value"])
        for k, v in items.items():
            writer.writerow([k, _strip_markup(str(v))])
    else:
        if not _quiet:
            console.print(f"[bold cyan]{title}[/bold cyan]")
        for k, v in items.items():
            console.print(f"  {k}: {v}")


# ---------------------------------------------------------------------------
# Log-level helpers (always plain, never affected by --format)
# ---------------------------------------------------------------------------


def warn(msg: str) -> None:
    console.print(f"[yellow]warning:[/yellow] {msg}")


def info(msg: str) -> None:
    console.print(msg)


def error(msg: str) -> None:
    console.print(f"[red]error:[/red] {msg}")
