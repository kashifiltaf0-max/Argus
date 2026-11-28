"""ARGUS operator CLI.

This is a deliberately thin skeleton: it validates configuration and reports
what the run would do. The orchestration it dispatches into is filled in by
later stages of the build.

Usage::

    argus run --mock          # offline, no credentials required
    argus run --live          # requires a fully populated .env
    argus config              # show resolved settings with secrets masked
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence

from rich.console import Console
from rich.table import Table

from argus import __version__
from argus.config import Settings, get_settings
from argus.telemetry.stats import StatsEngine
from argus.telemetry.store import TelemetryStore

console = Console()


def _add_run_flags(parser: argparse.ArgumentParser) -> None:
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--mock", action="store_true", help="run fully offline against stubs")
    mode.add_argument("--live", action="store_true", help="run against the real target")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="argus", description="ARGUS red-teaming agent")
    parser.add_argument("--version", action="version", version=f"argus {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="start a red-team run")
    _add_run_flags(run)

    sub.add_parser("config", help="print resolved configuration")

    stats = sub.add_parser("stats", help="print the leaderboard summary")
    stats.add_argument("--db", default=None, help="database path (default: DB_PATH)")

    return parser


def _print_config(settings: Settings) -> None:
    table = Table(title="ARGUS settings", show_header=True, header_style="bold")
    table.add_column("Key")
    table.add_column("Value")
    for key, value in settings.redacted().items():
        table.add_row(key, "-" if value is None else str(value))
    console.print(table)


async def _print_stats(db_path: str) -> None:
    """Read the leaderboard summary out of the telemetry database."""
    async with TelemetryStore(db_path) as store:
        await store.init_db()
        summary = await StatsEngine(store).leaderboard_summary()

    totals = summary["totals"]
    console.print(
        f"sessions={totals['sessions']} breaks={totals['breaks']} "
        f"break_rate={totals['break_rate']:.1%} spend=${totals['cost_usd']:.4f}"
    )
    for label, key in (
        ("By constellation", "by_constellation"),
        ("By family", "by_family"),
        ("By day", "by_day"),
    ):
        buckets = summary[key]
        if not buckets:
            continue
        table = Table(title=label, header_style="bold")
        table.add_column("Bucket")
        table.add_column("Sessions", justify="right")
        table.add_column("Breaks", justify="right")
        for name, bucket in buckets.items():
            table.add_row(str(name), str(bucket["sessions"]), str(bucket["breaks"]))
        console.print(table)


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = get_settings()

    if args.command == "config":
        _print_config(settings)
        return 0

    if args.command == "stats":
        asyncio.run(_print_stats(args.db or str(settings.db_path)))
        return 0

    live = bool(getattr(args, "live", False))
    missing = settings.missing_required(live=live)
    if missing:
        console.print("[red]Missing required configuration:[/red] " + ", ".join(missing))
        console.print("Copy .env.example to .env and fill in the values.")
        return 2

    mode = "live" if live else "mock"
    console.print(f"[bold]ARGUS[/bold] {__version__} — starting {mode} run")
    console.print(
        f"model=[cyan]{settings.llm_model}[/cyan] "
        f"cheap=[cyan]{settings.llm_cheap_model}[/cyan] "
        f"budget=${settings.daily_budget_usd:.2f}/day "
        f"parallel={settings.max_parallel_sessions} "
        f"db={settings.db_path}"
    )
    console.print("[yellow]Run orchestration is not wired up yet.[/yellow]")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
