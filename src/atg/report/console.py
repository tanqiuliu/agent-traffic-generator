"""End-of-run console report (rich tables)."""

from __future__ import annotations

from typing import Any

from rich.console import Console
from rich.table import Table


def _fmt(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:,.1f}"
    return str(value)


def render_summary(result: dict[str, Any], console: Console | None = None) -> None:
    console = console or Console()
    run = result.get("run", {})
    summary = result.get("summary", {})
    console.print()
    console.rule(f"[bold]{run.get('name', 'run')}[/bold] — "
                 f"{summary.get('total_transactions', 0)} transactions in "
                 f"{run.get('duration_s', 0)}s")

    table = Table(title="Scenarios", show_lines=False)
    for column in ("scenario", "total", "success", "errors", "timeouts", "dropped",
                   "achieved tps", "p50 ms", "p95 ms", "p99 ms", "p95 ttft ms", "goodput"):
        table.add_column(column, justify="right")
    for name, sc in summary.get("scenarios", {}).items():
        outcomes = sc.get("outcomes", {})
        latency = sc.get("latency_ms", {})
        ttft = sc.get("ttft_ms", {})
        goodput = sc.get("goodput")
        table.add_row(
            name,
            _fmt(sc.get("total")),
            _fmt(outcomes.get("success", 0)),
            _fmt(outcomes.get("error", 0) + outcomes.get("check_failed", 0)),
            _fmt(outcomes.get("timeout", 0)),
            _fmt(outcomes.get("dropped", 0)),
            _fmt(sc.get("achieved_tps")),
            _fmt(latency.get("p50")),
            _fmt(latency.get("p95")),
            _fmt(latency.get("p99")),
            _fmt(ttft.get("p95")) if ttft else "-",
            f"{goodput:.1%}" if goodput is not None else "-",
        )
    console.print(table)

    for name, sc in summary.get("scenarios", {}).items():
        pools = sc.get("user_pools")
        if not pools or len(pools) < 1:
            continue
        pool_table = Table(title=f"{name} — per user pool")
        for column in ("pool", "total", "success", "p50 ms", "p95 ms", "p99 ms"):
            pool_table.add_column(column, justify="right")
        for pool_name, bucket in pools.items():
            latency = bucket.get("latency_ms", {})
            pool_table.add_row(
                pool_name, _fmt(bucket.get("total")),
                _fmt(bucket.get("outcomes", {}).get("success", 0)),
                _fmt(latency.get("p50")), _fmt(latency.get("p95")), _fmt(latency.get("p99")),
            )
        console.print(pool_table)

    for name, sc in summary.get("scenarios", {}).items():
        reasons = sc.get("termination_reasons")
        if reasons:
            console.print(f"[dim]{name} termination reasons:[/dim] {reasons}")
        drops = sc.get("arrivals_dropped")
        if drops:
            console.print(f"[yellow]{name} dropped arrivals:[/yellow] {drops}")
