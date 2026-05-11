"""CLI table rendering helpers using `rich`.

Every analysis function returns plain lists/dicts; the renderers here
turn them into terminal output. Kept thin so future formats (JSON,
markdown) are easy to add without touching analysis logic.
"""

from __future__ import annotations

from typing import Any, Iterable, Sequence

from rich.console import Console
from rich.table import Table

console = Console()


def fmt_money(amount: float, *, currency: str = "$") -> str:
    """Format a money amount as $1,234.56 / -$1,234.56."""
    sign = "-" if amount < 0 else ""
    return f"{sign}{currency}{abs(amount):,.2f}"


def fmt_signed(amount: float) -> str:
    """For deltas / spend-as-positive views; preserves sign explicitly."""
    return f"{'-' if amount < 0 else ''}${abs(amount):,.2f}"


def render_table(
    title: str,
    columns: Sequence[str],
    rows: Iterable[Sequence[Any]],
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


def print_kv(title: str, items: dict[str, Any]) -> None:
    """Render a small key/value summary block."""
    console.print(f"[bold cyan]{title}[/bold cyan]")
    for k, v in items.items():
        console.print(f"  {k}: {v}")


def warn(msg: str) -> None:
    console.print(f"[yellow]warning:[/yellow] {msg}")


def info(msg: str) -> None:
    console.print(msg)


def error(msg: str) -> None:
    console.print(f"[red]error:[/red] {msg}")
