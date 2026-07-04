"""ATG command line: run / validate / plan / report."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from rich.console import Console

from atg.config.loader import import_run_modules, load_config
from atg.config.parsing import StageSpec


def _cmd_run(args: argparse.Namespace) -> int:
    from atg.engine.controller import LoadRunner
    from atg.report.console import render_summary

    config_path = Path(args.config).resolve()
    config = load_config(config_path)
    if args.ui or args.ui_port:
        from atg.config.schema import UiConfig

        config.run.ui = UiConfig(port=args.ui_port or 8787, hold=True)
    import_run_modules(config, config_path.parent)
    runner = LoadRunner(config, base_dir=config_path.parent, config_path=config_path)
    result = runner.execute()
    render_summary(result)
    if runner.ui_server is not None:  # --ui holds the dashboard open after the run
        Console().print(
            f"\ndashboard still serving at {runner.ui_server.url} — Ctrl-C to exit"
        )
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            runner.ui_server.stop()
    return 0


def _cmd_validate(args: argparse.Namespace) -> int:
    console = Console()
    config_path = Path(args.config).resolve()
    config = load_config(config_path)
    import_run_modules(config, config_path.parent)
    from atg.engine.transactions import resolve_transaction

    for scenario in config.scenarios:
        scenario.load.compiled_stages()
        resolve_transaction(scenario.transaction)
    console.print(f"[green]OK[/green] {config_path.name}: "
                  f"{len(config.scenarios)} scenario(s), "
                  f"{len(config.targets)} target(s), "
                  f"{len(config.user_pools)} user pool(s)")
    return 0


def _render_stage_chart(console: Console, name: str, stages: list[StageSpec],
                        mode: str) -> None:
    total = sum(s.duration for s in stages)
    console.print(f"\n[bold]{name}[/bold]  (mode={mode}, total {total:.0f}s)")
    if mode == "closed":
        for i, stage in enumerate(stages):
            console.print(f"  stage {i}: concurrency={stage.concurrency} "
                          f"for {stage.duration:.0f}s")
        return
    peak = max(max(s.start_rate, s.end_rate) for s in stages) or 1.0
    width = 60
    for i, stage in enumerate(stages):
        points = (0.0, 1.0) if stage.start_rate != stage.end_rate else (0.0,)
        for frac in points:
            rate = stage.rate_at(stage.duration * frac)
            bar = "█" * max(1, int(rate / peak * width)) if rate > 0 else ""
            label = f"stage {i}" if frac == 0.0 else "      ↳"
            console.print(f"  {label} {rate:8.2f}/s ({stage.duration:.0f}s) |{bar}")


def _cmd_plan(args: argparse.Namespace) -> int:
    console = Console()
    config_path = Path(args.config).resolve()
    config = load_config(config_path)
    for scenario in config.scenarios:
        stages = scenario.load.compiled_stages()
        _render_stage_chart(console, scenario.name, stages, scenario.load.mode)
    return 0


def _cmd_replay(args: argparse.Namespace) -> int:
    import asyncio

    from atg.engine.replay import load_run_artifacts, replay_transaction

    console = Console()
    selection = load_run_artifacts(args.run_dir, case_id=args.tx,
                                   config_path=args.config)
    original = selection.record
    console.print(f"replaying [bold]{original['case_id']}[/bold] "
                  f"(scenario={original['scenario']}, user={original['user_id']}, "
                  f"seed={original.get('seed')}) — "
                  f"original outcome: {original['outcome']}")
    fresh = asyncio.run(replay_transaction(selection))
    console.print_json(json.dumps(fresh.to_dict()))
    console.print(f"replay outcome: [bold]{fresh.outcome}[/bold] "
                  f"(original: {original['outcome']})")
    return 0 if fresh.outcome == "success" else 1


def _cmd_report(args: argparse.Namespace) -> int:
    from atg.report.console import render_summary

    with open(args.run_json) as f:
        result = json.load(f)
    render_summary(result)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="atg", description="Agent Traffic Generator — load testing for agentic systems"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="execute a load test")
    p_run.add_argument("config", help="path to the YAML run config")
    p_run.add_argument("--ui", action="store_true",
                       help="serve the live dashboard (held open after the run)")
    p_run.add_argument("--ui-port", type=int, default=None,
                       help="dashboard port (implies --ui; default 8787)")
    p_run.set_defaults(fn=_cmd_run)

    p_validate = sub.add_parser("validate", help="compile the plan without sending traffic")
    p_validate.add_argument("config")
    p_validate.set_defaults(fn=_cmd_validate)

    p_plan = sub.add_parser("plan", help="render the rate-vs-time schedule")
    p_plan.add_argument("config")
    p_plan.set_defaults(fn=_cmd_plan)

    p_replay = sub.add_parser(
        "replay", help="re-execute one recorded transaction with its original seed"
    )
    p_replay.add_argument("run_dir", help="a run output directory (out/<name>-<stamp>)")
    p_replay.add_argument("--tx", help="case id to replay (default: first failure)")
    p_replay.add_argument("--config", help="config path override if the run dir has none")
    p_replay.set_defaults(fn=_cmd_replay)

    p_report = sub.add_parser("report", help="re-render a report from run.json")
    p_report.add_argument("run_json")
    p_report.set_defaults(fn=_cmd_report)

    args = parser.parse_args(argv)
    try:
        return args.fn(args)
    except (ValueError, FileNotFoundError, NotImplementedError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
