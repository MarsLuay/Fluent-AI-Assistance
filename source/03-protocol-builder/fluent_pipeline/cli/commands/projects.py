"""CLI for the local Codex-friendly Fluent protocol builder."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from ...aliases import (
    alias_records,
    load_alias_maps,
    normalize_protocol_ir_aliases,
    resolve_alias,
)
from ...application_services import (
    ExpressionSymbolQueryRequest,
    InputInspectionRequest,
    ProjectImportRequest,  # noqa: F401
    explain_expression_symbol,
)
from ...application_services import (
    import_project as import_project_service,  # noqa: F401
)
from ...application_services import (
    inspect_input as inspect_input_service,
)
from ...config import (
    resolve_user_path,
)
from ...external_commands import (
    inspect_external_command,
    render_external_command_contract_markdown,
    write_external_command_contract,
)
from ...project_context import (
    active_project_name,
    clear_active_project,
    create_project_collection,
    list_project_collections,
    list_projects,
    load_project,
    load_project_collection,
    resolve_context_path,
    set_active_project,
)
from ...protocol_ir import (
    is_ir_bundle,
    load_ir_payload,
    migrate_protocol_ir,
    migrate_protocol_ir_bundle,
    write_ir_payload,
)
from ...runner import (
    PipelineError,
    run_fluentcoder,
)
from ...script_analysis import analyze_script, render_script_analysis_markdown
from ..rendering import normalize_progress_mode, progress_callback_from_mode
from ..runtime import _command_context, _print_process

ANALYSIS_REPORT_VERSION = "tecan.analysis_report.v1"



from ..runtime import cli_module


def _cmd_import_project(args: argparse.Namespace) -> int:
    cli = cli_module()
    request = cli.project_import_request_from_cli(args)
    result = cli.import_project(request)
    cli.print_project_import_result(result)
    return 0


def _cmd_inspect(args: argparse.Namespace) -> int:
    """Inspect ZEIA input structure without importing or generating."""
    result = inspect_input_service(
        InputInspectionRequest(input_path=resolve_user_path(args.input))
    )
    payload = result.to_dict()
    if args.as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(f"Input: {payload['input']}")
        print(f"Classification: {payload['classification']}")
        for archive in payload["archives"]:
            print(f"- {archive['path']}: {archive['classification']} ({archive['status']})")
        for diagnostic in payload["diagnostics"]:
            print(f"  [{diagnostic.get('code')}] {diagnostic.get('message')}", file=sys.stderr)
    return result.exit_code

def _cmd_list_projects(args: argparse.Namespace) -> int:
    projects = list_projects()
    if args.as_json:
        print(json.dumps(projects, indent=2, sort_keys=True))
        return 0
    active = active_project_name()
    if not projects:
        print("No project contexts imported yet.")
        return 0
    for project in projects:
        marker = "*" if project["name"] == active else " "
        print(
            f"{marker} {project['name']} "
            f"scripts={project['script_count']} "
            f"workspaces={project['workspace_count']} "
            f"objects={project['object_count']} "
            f"snapshots={project.get('snapshot_evidence_count', 0)}"
        )
    return 0

def _cmd_use_project(args: argparse.Namespace) -> int:
    ctx = set_active_project(args.name)
    print(f"Active project: {ctx.name}")
    print(f"  Root: {ctx.root}")
    return 0

def _cmd_current_project(args: argparse.Namespace) -> int:
    active = active_project_name()
    if not active:
        print("No active project context.")
        return 1
    ctx = load_project(active)
    print(f"Active project: {ctx.name}")
    print(f"  Root: {ctx.root}")
    return 0

def _cmd_clear_project(args: argparse.Namespace) -> int:
    clear_active_project()
    print("Active project cleared.")
    return 0

def _cmd_project_info(args: argparse.Namespace) -> int:
    cli = cli_module()
    request = cli.project_inspection_request_from_cli(args)
    result = cli.inspect_project(request)
    cli.print_project_inspection_result(result, as_json=args.as_json)
    return 0

def _cmd_project_find(args: argparse.Namespace) -> int:
    ctx = load_project(args.context)
    from fluent_pipeline.project_context import query_project

    payload = query_project(ctx, args.pattern, kind=args.kind, limit=args.limit)
    if args.as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0 if payload["match_count"] else 1
    matches = payload["matches"]
    if not matches:
        print(f"No project entries match {args.pattern!r}.")
        return 1
    for match in matches:
        name = match.get("object_name") or match.get("project_name") or Path(match.get("entry", "")).name
        entry = match.get("entry") or match.get("base_name") or ""
        print(f"  [{match.get('kind', 'object'):14s}] {name}  {entry}")
    print(f"\n{payload['match_count']} match(es).", end="")
    if payload.get("truncated"):
        print(f" truncated at limit={payload['limit']}.", end="")
    print()
    return 0

def _cmd_inspect_external_command(args: argparse.Namespace) -> int:
    ctx = load_project(args.context)
    report = inspect_external_command(
        ctx.manifest,
        context_root=ctx.root,
        command_name=args.command_name,
        module_name=args.module,
        source_script=args.source_script,
    )
    write_external_command_contract(
        report,
        json_path=args.json_out,
        markdown_path=args.markdown_out,
    )
    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        print(render_external_command_contract_markdown(report), end="")
    if not report.get("match_count"):
        raise PipelineError(
            f"No existing source usage found for external command {args.command_name!r}. "
            "Do not generate it until a source script or vendor contract is provided."
        )
    return 0

def _cmd_script_report(args: argparse.Namespace) -> int:
    ctx = _command_context(args.context)
    if ctx is None:
        raise PipelineError("script-report requires --context or an active project")
    out_dir = resolve_context_path(ctx, args.out_dir) if args.out_dir else ctx.reports_dir / "script_analysis"
    report = analyze_script(
        ctx,
        script=args.script,
        script_index=args.script_index,
        out_dir=out_dir,
        max_commands=args.max_commands,
    )
    if args.as_json:
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0
    artifacts = report.get("artifacts") or {}
    print(render_script_analysis_markdown(report).rstrip())
    if artifacts:
        print(f"\nScript analysis: {artifacts.get('script_analysis_markdown')}")
        print(f"Script analysis JSON: {artifacts.get('script_analysis_json')}")
        print(f"Recreate guide: {artifacts.get('recreate_markdown')}")
    return 0

def _cmd_create_collection(args: argparse.Namespace) -> int:
    progress_mode = normalize_progress_mode(getattr(args, "progress", "auto"))
    progress_callback = progress_callback_from_mode(progress_mode)
    if progress_mode in {"auto", "plain"}:
        print(f"Creating collection: {args.name}", file=sys.stderr, flush=True)
        print(file=sys.stderr, flush=True)
    started_at = time.monotonic()
    collection = create_project_collection(
        args.name,
        args.context,
        force=args.force,
        progress_callback=progress_callback,
    )
    elapsed_seconds = time.monotonic() - started_at
    manifest = collection.manifest
    print("Collection created successfully.")
    print(f"Name: {collection.name}")
    print(f"  Root:       {collection.root}")
    print(f"  Manifest:   {collection.root / 'manifest.json'}")
    print(f"  Report:     {collection.root / 'project_report.md'}")
    print(f"  Projects:   {len(manifest.get('source_projects', []))}")
    print(f"  Scripts:    {len(manifest.get('scripts', []))}")
    print(f"  Objects:    {len(manifest.get('objects', []))}")
    print(f"  Workspaces: {len(manifest.get('workspaces', []))}")
    print(f"  Snapshots:  {len(manifest.get('snapshot_evidence', []))}")
    print(f"  Elapsed:    {_format_collection_elapsed(elapsed_seconds)}")
    return 0


def _format_collection_elapsed(seconds: float) -> str:
    total_seconds = max(0, round(seconds))
    minutes, remaining_seconds = divmod(total_seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m {remaining_seconds}s"
    if minutes:
        return f"{minutes}m {remaining_seconds}s"
    return f"{remaining_seconds}s"

def _cmd_list_collections(args: argparse.Namespace) -> int:
    collections = list_project_collections()
    if args.as_json:
        print(json.dumps(collections, indent=2, sort_keys=True))
        return 0
    if not collections:
        print("No project collections created yet.")
        return 0
    for collection in collections:
        projects = ", ".join(collection.get("projects") or [])
        print(
            f"  {collection['name']} "
            f"projects={collection['project_count']} "
            f"scripts={collection['script_count']} "
            f"workspaces={collection['workspace_count']} "
            f"objects={collection['object_count']} "
            f"snapshots={collection.get('snapshot_evidence_count', 0)}"
        )
        if projects:
            print(f"    sources={projects}")
    return 0

def _cmd_collection_info(args: argparse.Namespace) -> int:
    collection = load_project_collection(args.name)
    if args.as_json:
        print(json.dumps(collection.manifest, indent=2, sort_keys=True))
        return 0
    report = collection.root / "project_report.md"
    if report.exists():
        print(report.read_text(encoding="utf-8").rstrip())
    else:
        manifest = collection.manifest
        print(f"Collection: {collection.name}")
        print(f"  Root:       {collection.root}")
        print(f"  Projects:   {len(manifest.get('source_projects', []))}")
        print(f"  Scripts:    {len(manifest.get('scripts', []))}")
        print(f"  Objects:    {len(manifest.get('objects', []))}")
        print(f"  Workspaces: {len(manifest.get('workspaces', []))}")
        print(f"  Snapshots:  {len(manifest.get('snapshot_evidence', []))}")
    return 0

def _cmd_catalog_info(args: argparse.Namespace) -> int:
    result = run_fluentcoder(["catalog", "info"])
    _print_process(result)
    return result.returncode

def _cmd_catalog_find(args: argparse.Namespace) -> int:
    command: list[str | Path] = ["catalog", "find", args.pattern]
    if args.category:
        command.extend(["--category", args.category])
    result = run_fluentcoder(command)
    _print_process(result)
    return result.returncode


def _cmd_expression_symbol(args: argparse.Namespace) -> int:
    result = explain_expression_symbol(
        ExpressionSymbolQueryRequest(
            symbol=args.symbol,
            target_version=args.target_version,
        )
    )
    payload = result.to_dict()
    if args.as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(f"Symbol: {payload.get('canonical_name') or payload.get('query')}")
        print(f"Status: {payload.get('status')}")
        print(f"Category: {payload.get('category') or 'unknown'}")
        print(f"Version: {payload.get('version_status')}")
        for signature in payload.get("signatures") or []:
            print(f"Signature: {signature.get('name')}({', '.join(signature.get('argument_types') or [])}) -> {signature.get('return_type')}")
    return 0 if payload.get("status") != "unknown" else 1

def _cmd_alias_list(args: argparse.Namespace) -> int:
    records = alias_records(load_alias_maps())
    if args.as_json:
        print(json.dumps({"aliases": records}, indent=2, sort_keys=True))
        return 0
    if not records:
        print("No aliases configured.")
        return 0
    for record in records:
        print(f"{record['kind']}: {record['alias']} -> {record['canonical']}")
    return 0

def _cmd_alias_resolve(args: argparse.Namespace) -> int:
    aliases = load_alias_maps()
    resolved = resolve_alias(args.name, args.kind, aliases)
    payload = {"kind": args.kind, "name": args.name, "resolved": resolved, "changed": resolved != args.name}
    if args.as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0
    print(f"{args.name} -> {resolved}")
    return 0

def _cmd_alias_normalize_ir(args: argparse.Namespace) -> int:
    ctx = _command_context(args.context)
    source = resolve_context_path(ctx, args.input)
    payload = load_ir_payload(source)
    if is_ir_bundle(payload):
        normalized = migrate_protocol_ir_bundle(payload, validate=False)
        normalized["protocols"] = [
            normalize_protocol_ir_aliases(protocol)
            for protocol in normalized.get("protocols") or []
        ]
    else:
        normalized = normalize_protocol_ir_aliases(migrate_protocol_ir(payload, validate=False))
    output = (
        resolve_context_path(ctx, args.output)
        if args.output
        else source.with_name(f"{source.stem}.alias-normalized{source.suffix}")
    )
    write_ir_payload(normalized, output)
    print(f"Alias-normalized IR: {output}")
    if ctx:
        print(f"Project context: {ctx.name}")
    return 0
