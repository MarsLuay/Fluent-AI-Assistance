"""CLI for the local Codex-friendly Fluent protocol builder."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys

from ...config import (
    resolve_user_path,
)
from ...project_catalog import ensure_project_catalog
from ...project_context import (
    resolve_context_path,
)
from ...reports import (
    compact_simulation,
    render_simulation_markdown,
)
from ...runner import (
    PipelineError,
    ensure_parent,
    write_json,
)

ANALYSIS_REPORT_VERSION = "tecan.analysis_report.v1"



from ..runtime import (
    _command_context,
    _print_process,
    _render_log_watch_markdown,
    _simulate_protocol,
    _simulate_protocol_with_log_watch,
    _simulator_app_dir,
)


def _cmd_simulate(args: argparse.Namespace) -> int:
    ctx = _command_context(args.context)
    protocol = resolve_context_path(ctx, args.input)
    catalog_db = ensure_project_catalog(ctx)
    log_watch = None
    if args.watch_log:
        result, data, log_watch = _simulate_protocol_with_log_watch(
            protocol,
            catalog_db=catalog_db,
            strict=args.strict,
            fail_on_opaque=args.fail_on_opaque,
            min_coverage=args.min_coverage,
            log_path=resolve_context_path(ctx, args.watch_log),
            script_filter=args.log_script,
        )
    else:
        result, data = _simulate_protocol(
            protocol,
            catalog_db=catalog_db,
            strict=args.strict,
            fail_on_opaque=args.fail_on_opaque,
            min_coverage=args.min_coverage,
        )

    if args.json_out and data is not None:
        json_out = resolve_context_path(ctx, args.json_out)
        write_json(json_out, data)
        print(f"Simulation JSON: {json_out}")

    if args.report:
        report = resolve_context_path(ctx, args.report)
        ensure_parent(report)
        report.write_text(render_simulation_markdown(protocol, data, result), encoding="utf-8")
        print(f"Simulation report: {report}")

    if log_watch is not None:
        log_report = resolve_context_path(ctx, args.log_report) if args.log_report else protocol.with_suffix(".logs.md")
        ensure_parent(log_report)
        log_report.write_text(_render_log_watch_markdown(protocol, log_watch), encoding="utf-8")
        print(f"Log watch report: {log_report}")
        print(f"Watched log lines: {len(log_watch.captured_lines)}")

    if data is not None:
        summary = compact_simulation(data)
        print(
            "Simulation "
            f"{summary['status']}; "
            f"steps={summary['total_executed_steps']}; "
            f"coverage={summary['modeled_coverage']}; "
            f"raw_xml={summary['raw_xml_generic_steps']}"
        )
        if summary["warnings"]:
            print(f"Warnings: {len(summary['warnings'])}")
        if summary["failure"]:
            print("Simulation failure is included in the report.", file=sys.stderr)
    else:
        _print_process(result)
    if ctx:
        print(f"Project context: {ctx.name}")
    return result.returncode

def _cmd_launch_simulator(args: argparse.Namespace) -> int:
    simulator_dir = _simulator_app_dir()
    if not simulator_dir.exists():
        raise PipelineError(f"Simulator app not found: {simulator_dir}")
    if shutil.which("npm") is None:
        raise PipelineError("Node.js/npm was not found on PATH. Install Node.js LTS before launching the simulator.")

    env = os.environ.copy()
    bundle = resolve_user_path(args.bundle) if args.bundle else None
    if bundle is not None:
        if not bundle.exists():
            raise PipelineError(f"Simulator bundle not found: {bundle}")
        env["TECAN_SIMULATOR_BUNDLE"] = str(bundle)

    node_modules = simulator_dir / "node_modules"
    if not node_modules.exists() and not args.skip_install:
        print("Installing simulator dependencies with npm install...")
        install = subprocess.run(["npm", "install"], check=False, cwd=simulator_dir)
        if install.returncode:
            return install.returncode
    elif not node_modules.exists():
        print("Warning: node_modules is missing and --skip-install was set.", file=sys.stderr)

    open_target = "/?sample=launch-bundle" if bundle is not None else "/"
    command = ["npm", "run", "dev", "--", "--host", args.host, "--port", str(args.port)]
    if args.strict_port:
        command.append("--strictPort")
    if not args.no_open:
        command.extend(["--open", open_target])

    print(f"Simulator app: {simulator_dir}")
    if bundle is not None:
        print(f"Preloaded bundle: {bundle}")
    print(f"Local URL: http://{args.host}:{args.port}{open_target}")
    print("Keep this process running while using the simulator.")
    return subprocess.call(command, cwd=simulator_dir, env=env)
