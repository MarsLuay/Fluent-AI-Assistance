"""SQLite project index for many Tecan `.zeia` archives."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tecan_common import native_acceleration
from tecan_common.performance import performance_marker

from .common import (
    _connect,
    _connection_arg,
    _sql_identifier_is_valid,
    fast_json_dumps,
    to_jsonable,
)
from .project_model import CanonicalProjectModel
from .zeia_adapters import ingest_zeia

SCHEMA_VERSION = "2"


def _lower_text(value: str) -> str:
    if type(value) is str and value.strip() == value:
        native = native_acceleration.ascii_casefold_trim_required(value)
        if native is not None:
            return native
    return value.lower()


def _normalize_kind_filter(kind: str | None) -> str | None:
    if not kind:
        return None
    stripped = kind.strip()
    lowered = _lower_text(stripped)
    return lowered.replace("-", "_").replace(" ", "_")


def require_current_index_schema(conn: sqlite3.Connection) -> None:
    """Refuse to read an index that was not rebuilt for this schema."""
    value = _metadata_value(conn, "schema_version")
    if value != SCHEMA_VERSION:
        raise ValueError(
            f"project index schema_version {value!r} is not {SCHEMA_VERSION!r}; "
            "rebuild the index with build_project_index (indexes are disposable caches)"
        )


SCHEMA_SQL = """
        CREATE TABLE IF NOT EXISTS metadata (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS zeia_files (
            id INTEGER PRIMARY KEY,
            path TEXT NOT NULL UNIQUE,
            file_name TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            indexed_at TEXT NOT NULL,
            entry_count INTEGER NOT NULL DEFAULT 0,
            script_count_total INTEGER NOT NULL DEFAULT 0,
            script_count_summarized INTEGER NOT NULL DEFAULT 0,
            object_count_summarized INTEGER NOT NULL DEFAULT 0,
            gwl_count_summarized INTEGER NOT NULL DEFAULT 0,
            extension_counts_json TEXT NOT NULL DEFAULT '{}',
            completeness_json TEXT NOT NULL DEFAULT '{}'
        );

        CREATE TABLE IF NOT EXISTS scripts (
            id INTEGER PRIMARY KEY,
            zeia_file_id INTEGER NOT NULL REFERENCES zeia_files(id) ON DELETE CASCADE,
            entry_path TEXT NOT NULL,
            object_name TEXT NOT NULL DEFAULT '',
            script_version TEXT NOT NULL DEFAULT '',
            checksum TEXT NOT NULL DEFAULT '',
            command_count INTEGER NOT NULL DEFAULT 0,
            family_counts_json TEXT NOT NULL DEFAULT '{}',
            command_counts_json TEXT NOT NULL DEFAULT '{}',
            warnings_json TEXT NOT NULL DEFAULT '[]',
            dependencies_json TEXT NOT NULL DEFAULT '{}'
        );

        CREATE TABLE IF NOT EXISTS commands (
            id INTEGER PRIMARY KEY,
            zeia_file_id INTEGER NOT NULL REFERENCES zeia_files(id) ON DELETE CASCADE,
            script_id INTEGER NOT NULL REFERENCES scripts(id) ON DELETE CASCADE,
            command_index INTEGER NOT NULL,
            command_type TEXT NOT NULL DEFAULT '',
            raw_type TEXT NOT NULL DEFAULT '',
            family TEXT NOT NULL DEFAULT '',
            line TEXT NOT NULL DEFAULT '',
            name TEXT NOT NULL DEFAULT '',
            fields_json TEXT NOT NULL DEFAULT '{}'
        );

        CREATE TABLE IF NOT EXISTS command_sequences (
            id INTEGER PRIMARY KEY,
            zeia_file_id INTEGER NOT NULL REFERENCES zeia_files(id) ON DELETE CASCADE,
            script_id INTEGER NOT NULL REFERENCES scripts(id) ON DELETE CASCADE,
            start_index INTEGER NOT NULL,
            length INTEGER NOT NULL,
            command_names TEXT NOT NULL,
            command_families TEXT NOT NULL,
            source_path TEXT NOT NULL DEFAULT '',
            metadata_json TEXT NOT NULL DEFAULT '{}'
        );

        CREATE TABLE IF NOT EXISTS catalog_objects (
            id INTEGER PRIMARY KEY,
            zeia_file_id INTEGER NOT NULL REFERENCES zeia_files(id) ON DELETE CASCADE,
            entry_path TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT '',
            object_name TEXT NOT NULL DEFAULT '',
            type_id TEXT NOT NULL DEFAULT '',
            functional_group TEXT NOT NULL DEFAULT '',
            footprint TEXT NOT NULL DEFAULT '',
            renderer TEXT NOT NULL DEFAULT '',
            names_json TEXT NOT NULL DEFAULT '[]',
            guids_json TEXT NOT NULL DEFAULT '[]'
        );

        CREATE TABLE IF NOT EXISTS worklists (
            id INTEGER PRIMARY KEY,
            zeia_file_id INTEGER NOT NULL REFERENCES zeia_files(id) ON DELETE CASCADE,
            entry_path TEXT NOT NULL,
            line_count INTEGER NOT NULL DEFAULT 0,
            transfer_pairs_estimate INTEGER NOT NULL DEFAULT 0,
            record_counts_json TEXT NOT NULL DEFAULT '{}',
            pipette_examples_json TEXT NOT NULL DEFAULT '[]'
        );

        CREATE TABLE IF NOT EXISTS entities (
            id INTEGER PRIMARY KEY,
            zeia_file_id INTEGER NOT NULL REFERENCES zeia_files(id) ON DELETE CASCADE,
            script_id INTEGER REFERENCES scripts(id) ON DELETE CASCADE,
            kind TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            value TEXT NOT NULL DEFAULT '',
            source_path TEXT NOT NULL DEFAULT '',
            command_index INTEGER,
            metadata_json TEXT NOT NULL DEFAULT '{}'
        );

        CREATE INDEX IF NOT EXISTS idx_zeia_path ON zeia_files(path);
        CREATE INDEX IF NOT EXISTS idx_scripts_name ON scripts(object_name);
        CREATE INDEX IF NOT EXISTS idx_commands_type ON commands(command_type);
        CREATE INDEX IF NOT EXISTS idx_commands_family ON commands(family);
        CREATE INDEX IF NOT EXISTS idx_sequences_names ON command_sequences(command_names);
        CREATE INDEX IF NOT EXISTS idx_entities_kind_name ON entities(kind, name);
        CREATE INDEX IF NOT EXISTS idx_entities_value ON entities(value);
"""
# Repo root: .../source/01-project-reader/tecan_reader/project_index.py → parents[3]
_REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_INDEX_PATH = (
    _REPO_ROOT
    / "ready-to-import"
    / "_shared"
    / "temp_files"
    / "build"
    / "tecan_project_index.sqlite"
)

ENTITY_KINDS = {
    "script",
    "worktable",
    "labware",
    "liquid_class",
    "carrier",
    "device_alias",
    "variable",
    "worklist",
    "subroutine",
    "hardware_pin",
    "custom_asset",
    "barcode",
    "dependency",
    "reference",
    "catalog_object",
}

_UNSET = object()


@dataclasses.dataclass
class IndexContext:
    """Context for indexing operations."""

    conn: sqlite3.Connection
    zeia_id: int
    script_id: int
    source_path: str


@dataclass
class EntityRecord:
    zeia_id: int
    script_id: int | None
    kind: str
    name: str
    value: str
    source_path: str
    metadata: dict[str, Any]
    command_index: int | None = None


def discover_zeia_paths(paths: Iterable[str | Path]) -> list[Path]:
    """Return unique `.zeia` files from explicit files or recursive directories."""
    discovered: list[Path] = []
    for raw_path in paths:
        path = Path(raw_path).expanduser()
        if path.is_dir():
            discovered.extend(
                sorted(item for item in path.rglob("*.zeia") if item.is_file())
            )
            continue
        if path.is_file() and _lower_text(path.suffix) == ".zeia":
            discovered.append(path)
            continue
        raise FileNotFoundError(f"No .zeia file found at {path}")

    unique: dict[str, Path] = {}
    for path in discovered:
        resolved = path.resolve()
        unique[str(resolved)] = resolved
    if not unique:
        raise FileNotFoundError("No .zeia files found")
    return [unique[key] for key in sorted(unique)]


def build_project_index(
    paths: Iterable[str | Path],
    db_path: str | Path = DEFAULT_INDEX_PATH,
    *,
    force: bool = False,
    script_limit: int | None = None,
    object_limit: int | None = None,
    max_member_uncompressed_bytes: int | None | object = _UNSET,
    max_compression_ratio: float | None | object = _UNSET,
) -> dict[str, Any]:
    """Build or refresh a searchable SQLite index for one or more ZEIA files."""
    with performance_marker("project_index.input_discovery") as metrics:
        zeia_paths = discover_zeia_paths(paths)
        metrics["archive_count"] = len(zeia_paths)
    database = Path(db_path)
    if force and database.exists():
        database.unlink()
    database.parent.mkdir(parents=True, exist_ok=True)

    conn = _connect(database)
    try:
        with performance_marker("project_index.schema_setup"):
            _initialize_database(conn)
        indexed_files = []
        for zeia_path in zeia_paths:
            ingest_kwargs: dict[str, Any] = {
                "script_limit": script_limit,
                "object_limit": object_limit,
            }
            if max_member_uncompressed_bytes is not _UNSET:
                ingest_kwargs["max_member_uncompressed_bytes"] = max_member_uncompressed_bytes
            if max_compression_ratio is not _UNSET:
                ingest_kwargs["max_compression_ratio"] = max_compression_ratio
            with performance_marker("project_index.archive_ingestion"):
                model = ingest_zeia(zeia_path, **ingest_kwargs)
            with performance_marker("project_index.sqlite_archive_write"):
                _index_archive(conn, zeia_path, model)
            indexed_files.append(str(zeia_path))
        with performance_marker("project_index.sqlite_commit"):
            conn.commit()
        with performance_marker("project_index.summary_queries"):
            summary = summarize_project_index(conn)
    finally:
        conn.close()

    return {
        **summary,
        "kind": "project_index_build",
        "database": str(database),
        "indexed_files": indexed_files,
    }


def summarize_project_index(
    db_path_or_conn: str | Path | sqlite3.Connection,
) -> dict[str, Any]:
    """Return project-level counts and file summaries from an index."""
    conn, should_close, database = _connection_arg(db_path_or_conn)
    try:
        require_current_index_schema(conn)
        entity_counts = {
            row["kind"]: row["count"]
            for row in conn.execute(
                "SELECT kind, COUNT(*) AS count FROM entities GROUP BY kind ORDER BY kind"
            )
        }
        command_family_counts = {row["family"]: row["count"] for row in conn.execute("""
                SELECT family, COUNT(*) AS count
                FROM commands
                GROUP BY family
                ORDER BY count DESC, family
                """)}
        files = [dict(row) for row in conn.execute("""
                SELECT path, file_name, sha256, indexed_at, entry_count,
                       script_count_total, script_count_summarized,
                       object_count_summarized, gwl_count_summarized,
                       completeness_json
                FROM zeia_files
                ORDER BY file_name, path
                """)]
        for file in files:
            try:
                file["completeness"] = json.loads(file.pop("completeness_json") or "{}")
            except (TypeError, ValueError):
                file["completeness"] = {}
        return {
            "kind": "project_index_summary",
            "database": database,
            "schema_version": _metadata_value(conn, "schema_version"),
            "zeia_file_count": _count(conn, "zeia_files"),
            "script_count": _count(conn, "scripts"),
            "command_count": _count(conn, "commands"),
            "catalog_object_count": _count(conn, "catalog_objects"),
            "worklist_count": _count(conn, "worklists"),
            "command_sequence_count": _count(conn, "command_sequences"),
            "entity_counts": entity_counts,
            "command_family_counts": command_family_counts,
            "files": files,
        }
    finally:
        if should_close:
            conn.close()


def search_project_index(
    db_path: str | Path,
    query: str,
    *,
    kind: str | None = None,
    limit: int = 25,
) -> dict[str, Any]:
    """Search indexed ZEIA files, scripts, entities, commands, and sequences."""
    database = Path(db_path)
    conn = _connect(database)
    try:
        require_current_index_schema(conn)
        normalized_kind = _normalize_kind_filter(kind)
        rows = _search_rows(conn, query=query, kind=normalized_kind, limit=limit)
        return {
            "kind": "project_index_search",
            "database": str(database),
            "query": query,
            "kind_filter": normalized_kind or "",
            "result_count": len(rows),
            "results": rows,
        }
    finally:
        conn.close()


def find_entity_candidates(
    db_path: str | Path,
    identifier: str,
    *,
    kind: str | None = None,
) -> dict[str, Any]:
    """Return every exact entity match without silently selecting one.

    Readiness uses the canonical model directly, but indexed callers need the
    same ambiguity-safe lookup when resolving a previously built database.
    """
    database = Path(db_path)
    conn = _connect(database)
    try:
        raw_identifier = str(identifier)
        native_needle = (
            native_acceleration.ascii_casefold_trim_required(raw_identifier)
            if (
                type(raw_identifier) is str
                and raw_identifier.strip() == raw_identifier
            )
            else None
        )
        needle = (
            native_needle
            if native_needle is not None
            else raw_identifier.casefold()
        )
        normalized_kind = _normalize_kind_filter(kind)
        rows = conn.execute(
            """
            SELECT e.kind, e.name, e.value, e.source_path, e.command_index,
                   e.metadata_json, z.path AS zeia_file, s.object_name AS script_name
            FROM entities e
            JOIN zeia_files z ON z.id = e.zeia_file_id
            LEFT JOIN scripts s ON s.id = e.script_id
            WHERE (lower(e.name) = ? OR lower(e.value) = ? OR lower(e.metadata_json) LIKE ?)
              AND (? IS NULL OR e.kind = ?)
            ORDER BY e.kind, e.name, z.path, e.source_path
            """,
            (needle, needle, f'%"guid": "{needle}"%', normalized_kind, normalized_kind),
        ).fetchall()
        candidates = [
            {
                "kind": row["kind"],
                "name": row["name"],
                "value": row["value"],
                "zeia_file": row["zeia_file"],
                "script": row["script_name"] or "",
                "source_path": row["source_path"],
                "command_index": row["command_index"],
                "metadata": _loads(row["metadata_json"]),
            }
            for row in rows
        ]
        return {
            "identifier": identifier,
            "kind": normalized_kind or "",
            "status": "missing" if not candidates else "unique" if len(candidates) == 1 else "ambiguous",
            "count": len(candidates),
            "candidates": candidates,
        }
    finally:
        conn.close()


def _initialize_database(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_SQL)
    columns = {
        str(row[1]) for row in conn.execute("PRAGMA table_info(zeia_files)")
    }
    if "completeness_json" not in columns:
        conn.execute(
            "ALTER TABLE zeia_files ADD COLUMN completeness_json TEXT NOT NULL DEFAULT '{}'"
        )
    conn.execute(
        "INSERT OR REPLACE INTO metadata(key, value) VALUES('schema_version', ?)",
        (SCHEMA_VERSION,),
    )


def _index_archive(
    conn: sqlite3.Connection,
    zeia_path: Path,
    report: CanonicalProjectModel | Mapping[str, Any],
) -> None:
    """Index canonical entities, accepting only a compatibility report fallback."""
    model = (
        report
        if isinstance(report, CanonicalProjectModel)
        else getattr(report, "canonical_model", None)
    )
    if not isinstance(model, CanonicalProjectModel):
        model = CanonicalProjectModel.from_inspection(
            report,
            source_archive=zeia_path,
        )
    view = model.inspection_report()
    archive_path = str(zeia_path.resolve())
    existing = conn.execute(
        "SELECT id FROM zeia_files WHERE path = ?", (archive_path,)
    ).fetchone()
    if existing:
        conn.execute("DELETE FROM zeia_files WHERE id = ?", (existing["id"],))

    cursor = conn.execute(
        """
        INSERT INTO zeia_files(
            path, file_name, sha256, indexed_at, entry_count,
            script_count_total, script_count_summarized,
            object_count_summarized, gwl_count_summarized,
            extension_counts_json, completeness_json
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            archive_path,
            zeia_path.name,
            _sha256(zeia_path),
            datetime.now(UTC).isoformat(),
            int(view.get("entry_count") or 0),
            int(view.get("script_count_total") or 0),
            int(view.get("script_count_summarized") or 0),
            int(view.get("object_count_summarized") or 0),
            int(view.get("gwl_count_summarized") or 0),
            _dump(view.get("extension_counts", {})),
            _dump(view.get("completeness", {})),
        ),
    )
    zeia_id = int(cursor.lastrowid)

    for script in model.scripts:
        _index_script(conn, zeia_id, script)
    for obj in model.objects:
        _index_object(conn, zeia_id, obj)
    for gwl in model.worklists:
        _index_worklist(conn, zeia_id, gwl)


def _index_script(
    conn: sqlite3.Connection, zeia_id: int, script: dict[str, Any]
) -> None:
    source_path = script.get("source") or ""
    cursor = conn.execute(
        """
        INSERT INTO scripts(
            zeia_file_id, entry_path, object_name, script_version, checksum,
            command_count, family_counts_json, command_counts_json,
            warnings_json, dependencies_json
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            zeia_id,
            source_path,
            script.get("object_name") or "",
            script.get("script_version") or "",
            script.get("checksum") or "",
            int(script.get("command_count") or 0),
            _dump(script.get("family_counts", {})),
            _dump(script.get("command_counts", {})),
            _dump(script.get("warnings", [])),
            _dump(script.get("dependencies", {})),
        ),
    )
    script_id = int(cursor.lastrowid)
    script_name = script.get("object_name") or source_path
    _insert_entity(
        conn,
        EntityRecord(
            zeia_id,
            script_id,
            "script",
            script_name,
            script.get("script_version") or "",
            source_path,
            _record_metadata(
                script,
                checksum=script.get("checksum") or "",
            ),
        ),
    )
    _index_references(conn, zeia_id, script_id, script)
    _index_variables(conn, zeia_id, script_id, script)
    _index_dependencies(conn, zeia_id, script_id, script)
    _index_commands(conn, zeia_id, script_id, script)
    _index_command_sequences(conn, zeia_id, script_id, script)


def _index_references(
    conn: sqlite3.Connection,
    zeia_id: int,
    script_id: int,
    script: dict[str, Any],
) -> None:
    source_path = script.get("source") or ""
    for ref in script.get("references", []):
        type_id = ref.get("type_id") or ""
        object_name = ref.get("object_name") or ref.get("guid") or ""
        metadata = {"type_id": type_id, "guid": ref.get("guid") or ""}
        kind = "worktable" if "worktable" in _lower_text(type_id) else "reference"
        _insert_entity(
            conn,
            EntityRecord(zeia_id, script_id, kind, object_name, type_id, source_path, metadata),
        )
        if kind != "reference":
            _insert_entity(
                conn,
                EntityRecord(
                    zeia_id,
                    script_id,
                    "reference",
                    object_name,
                    type_id,
                    source_path,
                    metadata,
                ),
            )


def _index_variables(
    conn: sqlite3.Connection,
    zeia_id: int,
    script_id: int,
    script: dict[str, Any],
) -> None:
    source_path = script.get("source") or ""
    for variable in script.get("variables", []):
        _insert_entity(
            conn,
            EntityRecord(
                zeia_id,
                script_id,
                "variable",
                variable.get("name") or "",
                variable.get("type") or "",
                source_path,
                {
                    "scope": variable.get("scope") or "",
                    "query_on_startup": variable.get("query_on_startup") or "",
                    "read_only": variable.get("read_only") or "",
                },
            ),
        )
    for prompt in script.get("query_prompts", []):
        _insert_entity(
            conn,
            EntityRecord(
                zeia_id,
                script_id,
                "variable",
                prompt.get("name") or "",
                prompt.get("prompt") or "",
                source_path,
                {
                    "role": "query_prompt",
                    "minimum": prompt.get("minimum") or "",
                    "maximum": prompt.get("maximum") or "",
                    "line": prompt.get("line") or "",
                },
            ),
        )
    for set_variable in script.get("set_variables", []):
        _insert_entity(
            conn,
            EntityRecord(
                zeia_id,
                script_id,
                "variable",
                set_variable.get("name") or "",
                set_variable.get("value") or "",
                source_path,
                {"role": "set_variable", "line": set_variable.get("line") or ""},
            ),
        )


def _index_dependencies(
    conn: sqlite3.Connection,
    zeia_id: int,
    script_id: int,
    script: dict[str, Any],
) -> None:
    source_path = script.get("source") or ""
    dependencies = script.get("dependencies", {})
    dependency_kind_map = {
        "labware_names": "labware",
        "rack_labels": "labware",
        "rack_types": "carrier",
        "liquid_classes": "liquid_class",
        "device_aliases": "device_alias",
        "external_or_worklist_refs": "worklist",
        "workspace_guids": "worktable",
        "subroutine_refs": "subroutine",
        "pin_refs": "hardware_pin",
        "worktable_pin_locations": "hardware_pin",
        "custom_asset_refs": "custom_asset",
        "barcode_refs": "barcode",
    }
    for dep_key, values in dependencies.items():
        for value in values:
            _insert_entity(
                conn,
                EntityRecord(
                    zeia_id,
                    script_id,
                    dependency_kind_map.get(dep_key, "dependency"),
                    value,
                    dep_key,
                    source_path,
                    {"dependency_key": dep_key},
                ),
            )
            _insert_entity(
                conn,
                EntityRecord(
                    zeia_id,
                    script_id,
                    "dependency",
                    value,
                    dep_key,
                    source_path,
                    {"dependency_key": dep_key},
                ),
            )


def _index_commands(
    conn: sqlite3.Connection,
    zeia_id: int,
    script_id: int,
    script: dict[str, Any],
) -> None:
    source_path = script.get("source") or ""
    commands = script.get("commands", [])
    conn.executemany(
        """
        INSERT INTO commands(
            zeia_file_id, script_id, command_index, command_type, raw_type,
            family, line, name, fields_json
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            (
                zeia_id,
                script_id,
                int(command.get("index") or 0),
                command.get("type") or "",
                command.get("raw_type") or "",
                command.get("family") or "",
                command.get("line") or "",
                command.get("name") or "",
                _dump(command.get("fields", {})),
            )
            for command in commands
        ),
    )

    entity_rows = native_acceleration.project_index_command_field_entity_rows(
        commands, zeia_id, script_id, source_path
    )
    if entity_rows is None:
        ctx = IndexContext(conn, zeia_id, script_id, source_path)
        for command in commands:
            command_index = int(command.get("index") or 0)
            fields = command.get("fields", {})
            _index_command_field_entities(
                ctx,
                command_index,
                fields,
                command.get("family") or "",
            )
    elif entity_rows:
        conn.executemany(
            """
            INSERT INTO entities(
                zeia_file_id, script_id, kind, name, value, source_path,
                command_index, metadata_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            entity_rows,
        )


def _index_command_field_entities(
    ctx: IndexContext,
    command_index: int,
    fields: dict[str, Any],
    family: str,
) -> None:
    field_kind_map = {
        "LabwareName": "labware",
        "RackLabel": "labware",
        "RackType": "carrier",
        "LiquidClassName": "liquid_class",
        "LiquidClassNameBySelection": "liquid_class",
        "DeviceAlias": "device_alias",
        "WorklistName": "worklist",
    }
    for field_name, kind in field_kind_map.items():
        value = str(fields.get(field_name) or "").strip()
        if not value:
            continue
        _insert_entity(
            ctx.conn,
            EntityRecord(
                ctx.zeia_id,
                ctx.script_id,
                kind,
                value,
                field_name,
                ctx.source_path,
                {"field": field_name, "family": family},
                command_index,
            ),
        )
    for field_name in ("FileName", "Path"):
        value = str(fields.get(field_name) or "").strip()
        if not value:
            continue
        kind = (
            "worklist"
            if family == "Worklist" or _lower_text(value).endswith(".gwl")
            else "dependency"
        )
        _insert_entity(
            ctx.conn,
            EntityRecord(
                ctx.zeia_id,
                ctx.script_id,
                kind,
                value,
                field_name,
                ctx.source_path,
                {"field": field_name, "family": family},
                command_index,
            ),
        )


def _index_command_sequences(
    conn: sqlite3.Connection,
    zeia_id: int,
    script_id: int,
    script: dict[str, Any],
) -> None:
    commands = script.get("commands", [])
    source_path = script.get("source") or ""
    sequence_data = native_acceleration.project_index_command_sequence_rows(
        commands, zeia_id, script_id, source_path
    )
    if sequence_data is None:
        sequence_data = []
        for window_size in (2, 3, 4, 5):
            if len(commands) < window_size:
                continue
            for start in range(len(commands) - window_size + 1):
                window = commands[start : start + window_size]
                command_names = " > ".join(
                    command.get("type") or "" for command in window
                )
                command_families = " > ".join(
                    command.get("family") or "" for command in window
                )
                sequence_data.append(
                    (
                        zeia_id,
                        script_id,
                        int(window[0].get("index") or start + 1),
                        window_size,
                        command_names,
                        command_families,
                        source_path,
                        _dump(
                            {
                                "lines": [
                                    command.get("line") or "" for command in window
                                ],
                                "raw_types": [
                                    command.get("raw_type") or "" for command in window
                                ],
                            }
                        ),
                    )
                )

    if sequence_data:
        conn.executemany(
            """
            INSERT INTO command_sequences(
                zeia_file_id, script_id, start_index, length,
                command_names, command_families, source_path, metadata_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            sequence_data
        )


def _index_object(conn: sqlite3.Connection, zeia_id: int, obj: dict[str, Any]) -> None:
    source_path = obj.get("source") or ""
    conn.execute(
        """
        INSERT INTO catalog_objects(
            zeia_file_id, entry_path, kind, object_name, type_id,
            functional_group, footprint, renderer, names_json, guids_json
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            zeia_id,
            source_path,
            obj.get("kind") or "",
            obj.get("object_name") or "",
            obj.get("type_id") or "",
            obj.get("functional_group") or "",
            obj.get("footprint") or "",
            obj.get("renderer") or "",
            _dump(obj.get("names", [])),
            _dump(obj.get("guids", [])),
        ),
    )
    object_name = obj.get("object_name") or source_path
    object_kind = _entity_kind_for_object(obj)
    metadata = _record_metadata(
        obj,
        object_kind=obj.get("kind") or "",
        type_id=obj.get("type_id") or "",
        functional_group=obj.get("functional_group") or "",
        footprint=obj.get("footprint") or "",
        renderer=obj.get("renderer") or "",
        guids=obj.get("guids", []),
    )
    _insert_entity(
        conn,
        EntityRecord(
            zeia_id,
            None,
            object_kind,
            object_name,
            obj.get("kind") or "",
            source_path,
            metadata,
        ),
    )
    if object_kind != "catalog_object":
        _insert_entity(
            conn,
            EntityRecord(
                zeia_id,
                None,
                "catalog_object",
                object_name,
                obj.get("kind") or "",
                source_path,
                metadata,
            ),
        )
    for name in obj.get("names", []):
        _insert_entity(
            conn,
            EntityRecord(zeia_id, None, object_kind, name, "object_name", source_path, metadata),
        )


def _index_worklist(
    conn: sqlite3.Connection, zeia_id: int, gwl: dict[str, Any]
) -> None:
    source_path = gwl.get("source") or ""
    conn.execute(
        """
        INSERT INTO worklists(
            zeia_file_id, entry_path, line_count, transfer_pairs_estimate,
            record_counts_json, pipette_examples_json
        )
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            zeia_id,
            source_path,
            int(gwl.get("line_count") or 0),
            int(gwl.get("transfer_pairs_estimate") or 0),
            _dump(gwl.get("record_counts", {})),
            _dump(gwl.get("pipette_examples", [])),
        ),
    )
    _insert_entity(
        conn,
        EntityRecord(
            zeia_id,
            None,
            "worklist",
            Path(source_path).name or source_path,
            source_path,
            source_path,
            _record_metadata(
                gwl,
                line_count=gwl.get("line_count") or 0,
                transfer_pairs_estimate=gwl.get("transfer_pairs_estimate") or 0,
                record_counts=gwl.get("record_counts", {}),
            ),
        ),
    )
    for example in gwl.get("pipette_examples", []):
        if example.get("rack_label"):
            _insert_entity(
                conn,
                EntityRecord(
                    zeia_id,
                    None,
                    "labware",
                    example["rack_label"],
                    "gwl_rack_label",
                    source_path,
                    {
                        "line": example.get("line") or "",
                        "operation": example.get("operation") or "",
                    },
                ),
            )
        if example.get("rack_type"):
            _insert_entity(
                conn,
                EntityRecord(
                    zeia_id,
                    None,
                    "carrier",
                    example["rack_type"],
                    "gwl_rack_type",
                    source_path,
                    {
                        "line": example.get("line") or "",
                        "operation": example.get("operation") or "",
                    },
                ),
            )
        if example.get("liquid_class"):
            _insert_entity(
                conn,
                EntityRecord(
                    zeia_id,
                    None,
                    "liquid_class",
                    example["liquid_class"],
                    "gwl_liquid_class",
                    source_path,
                    {
                        "line": example.get("line") or "",
                        "operation": example.get("operation") or "",
                    },
                ),
            )


def _record_metadata(
    record: Mapping[str, Any],
    **fields: Any,
) -> dict[str, Any]:
    metadata = dict(record.get("source_metadata") or {})
    provenance = record.get("provenance")
    if provenance:
        metadata["provenance"] = provenance
    metadata.update(fields)
    return metadata


def _insert_entity(
    conn: sqlite3.Connection,
    entity: EntityRecord,
) -> None:
    name = str(entity.name or "").strip()
    value = str(entity.value or "").strip()
    if not name and not value:
        return
    conn.execute(
        """
        INSERT INTO entities(
            zeia_file_id, script_id, kind, name, value, source_path,
            command_index, metadata_json
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            entity.zeia_id,
            entity.script_id,
            entity.kind,
            name,
            value,
            entity.source_path,
            entity.command_index,
            _dump(entity.metadata),
        ),
    )


def _entity_kind_for_object(obj: dict[str, Any]) -> str:
    object_kind = _lower_text(str(obj.get("kind") or ""))
    haystack = _lower_text(
        " ".join(
            str(value or "")
            for value in (
                obj.get("object_name"),
                obj.get("type_id"),
                obj.get("functional_group"),
                obj.get("footprint"),
                obj.get("renderer"),
                obj.get("source"),
                " ".join(obj.get("names", [])),
            )
        )
    )
    if object_kind == "workspace" or "worktable" in haystack:
        return "worktable"
    if object_kind == "liquid_class":
        return "liquid_class"
    if "carrier" in haystack or object_kind == "site":
        return "carrier"
    if object_kind == "component":
        return "labware"
    if object_kind == "asset":
        return "custom_asset"
    if object_kind == "connector" and obj.get("pin_refs"):
        return "hardware_pin"
    return "catalog_object"


def _search_rows(
    conn: sqlite3.Connection,
    *,
    query: str,
    kind: str | None,
    limit: int,
) -> list[dict[str, Any]]:
    pattern = f"%{_lower_text(query)}%"
    candidates: list[dict[str, Any]] = []
    if kind not in {"command", "command_sequence"}:
        candidates.extend(_search_entities(conn, pattern, kind=kind, limit=limit))
    if kind in (None, "script"):
        candidates.extend(_search_scripts(conn, pattern, limit=limit))
    if kind in (None, "command"):
        candidates.extend(_search_commands(conn, pattern, limit=limit))
    if kind in (None, "command_sequence"):
        candidates.extend(_search_sequences(conn, pattern, limit=limit))
    return _dedupe_results(candidates)[:limit]


def _search_entities(
    conn: sqlite3.Connection,
    pattern: str,
    *,
    kind: str | None,
    limit: int,
) -> list[dict[str, Any]]:
    params: list[Any] = [pattern, pattern, pattern, pattern, pattern, kind, kind, limit]
    rows = conn.execute(
        """
        SELECT e.kind, e.name, e.value, e.source_path, e.command_index,
               e.metadata_json, z.path AS zeia_file, s.object_name AS script_name
        FROM entities e
        JOIN zeia_files z ON z.id = e.zeia_file_id
        LEFT JOIN scripts s ON s.id = e.script_id
        WHERE (
            lower(e.kind) LIKE ?
            OR lower(e.name) LIKE ?
            OR lower(e.value) LIKE ?
            OR lower(e.source_path) LIKE ?
            OR lower(e.metadata_json) LIKE ?
        )
        AND (? IS NULL OR e.kind = ?)
        ORDER BY e.kind, e.name, z.file_name, e.source_path
        LIMIT ?
        """,
        params,
    )
    return [
        {
            "kind": row["kind"],
            "match_type": "entity",
            "name": row["name"],
            "value": row["value"],
            "zeia_file": row["zeia_file"],
            "script": row["script_name"] or "",
            "source_path": row["source_path"],
            "command_index": row["command_index"],
            "metadata": _loads(row["metadata_json"]),
        }
        for row in rows
    ]


def _search_scripts(
    conn: sqlite3.Connection, pattern: str, *, limit: int
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT s.object_name, s.entry_path, s.script_version, s.checksum,
               s.command_count, s.dependencies_json, z.path AS zeia_file
        FROM scripts s
        JOIN zeia_files z ON z.id = s.zeia_file_id
        WHERE (
            lower(s.object_name) LIKE ?
            OR lower(s.entry_path) LIKE ?
            OR lower(s.dependencies_json) LIKE ?
            OR lower(s.family_counts_json) LIKE ?
            OR lower(s.command_counts_json) LIKE ?
        )
        ORDER BY s.object_name, z.file_name
        LIMIT ?
        """,
        (pattern, pattern, pattern, pattern, pattern, limit),
    )
    return [
        {
            "kind": "script",
            "match_type": "script",
            "name": row["object_name"],
            "value": f"{row['command_count']} commands",
            "zeia_file": row["zeia_file"],
            "script": row["object_name"],
            "source_path": row["entry_path"],
            "command_index": None,
            "metadata": {
                "script_version": row["script_version"],
                "checksum": row["checksum"],
                "dependencies": _loads(row["dependencies_json"]),
            },
        }
        for row in rows
    ]


def _search_commands(
    conn: sqlite3.Connection, pattern: str, *, limit: int
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT c.command_index, c.command_type, c.raw_type, c.family, c.line,
               c.name, c.fields_json, s.object_name AS script_name,
               s.entry_path, z.path AS zeia_file
        FROM commands c
        JOIN scripts s ON s.id = c.script_id
        JOIN zeia_files z ON z.id = c.zeia_file_id
        WHERE (
            lower(c.command_type) LIKE ?
            OR lower(c.raw_type) LIKE ?
            OR lower(c.family) LIKE ?
            OR lower(c.name) LIKE ?
            OR lower(c.fields_json) LIKE ?
        )
        ORDER BY z.file_name, s.object_name, c.command_index
        LIMIT ?
        """,
        (pattern, pattern, pattern, pattern, pattern, limit),
    )
    return [
        {
            "kind": "command",
            "match_type": "command",
            "name": row["command_type"],
            "value": row["name"] or row["family"],
            "zeia_file": row["zeia_file"],
            "script": row["script_name"],
            "source_path": row["entry_path"],
            "command_index": row["command_index"],
            "metadata": {
                "raw_type": row["raw_type"],
                "family": row["family"],
                "line": row["line"],
                "fields": _loads(row["fields_json"]),
            },
        }
        for row in rows
    ]


def _search_sequences(
    conn: sqlite3.Connection, pattern: str, *, limit: int
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT q.start_index, q.length, q.command_names, q.command_families,
               q.source_path, q.metadata_json, s.object_name AS script_name,
               z.path AS zeia_file
        FROM command_sequences q
        JOIN scripts s ON s.id = q.script_id
        JOIN zeia_files z ON z.id = q.zeia_file_id
        WHERE lower(q.command_names) LIKE ? OR lower(q.command_families) LIKE ?
        ORDER BY z.file_name, s.object_name, q.start_index, q.length
        LIMIT ?
        """,
        (pattern, pattern, limit),
    )
    return [
        {
            "kind": "command_sequence",
            "match_type": "command_sequence",
            "name": row["command_names"],
            "value": row["command_families"],
            "zeia_file": row["zeia_file"],
            "script": row["script_name"],
            "source_path": row["source_path"],
            "command_index": row["start_index"],
            "metadata": {"length": row["length"], **_loads(row["metadata_json"])},
        }
        for row in rows
    ]


def _dedupe_results(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    native_indices = native_acceleration.project_index_dedupe_indices_required(results)
    if native_indices is not None:
        return [results[index] for index in native_indices]
    seen: set[tuple[Any, ...]] = set()
    out: list[dict[str, Any]] = []
    for result in results:
        key = (
            result.get("kind"),
            result.get("match_type"),
            result.get("name"),
            result.get("zeia_file"),
            result.get("script"),
            result.get("source_path"),
            result.get("command_index"),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(result)
    return out


def _metadata_value(conn: sqlite3.Connection, key: str) -> str:
    row = conn.execute("SELECT value FROM metadata WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else ""


def _count(conn: sqlite3.Connection, table: str) -> int:
    if not _sql_identifier_is_valid(table):
        raise ValueError(f"Invalid table name: {table}")

    # Securely validate against a schema-derived allowlist
    allowed_tables = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if table not in allowed_tables:
        raise ValueError(f"Table name not found in schema: {table}")

    escaped_table = '"' + table.replace('"', '""') + '"'
    # nosec B608 - Table name is validated against sqlite_master schema above.
    row = conn.execute(f"SELECT COUNT(*) AS count FROM {escaped_table}").fetchone()  # nosec B608
    return int(row["count"] or 0)


def _sha256(path: Path) -> str:
    native = native_acceleration.sha256_file_required(path)
    if native is not None:
        return native
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _dump(value: Any) -> str:
    try:
        return fast_json_dumps(value)
    except TypeError:
        return fast_json_dumps(to_jsonable(value))


def _loads(value: str) -> Any:
    if not value:
        return {}
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value
