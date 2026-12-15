"""Catalog indexer — scans a FluentControl install and writes the SQL index.

One public entry point: `build_index(install_path, db_path)`. Walks the
`SystemSpecific/Worktable/Components/`, `Workspaces/`, and `Sites/`
sub-directories of the install, parses each XCMP/XWSP/XSIT, infers the
component category, and inserts rows into `install_index.db`. Connectors are
indexed from site-referenced ``.xcon`` files by default; opt in to a full
``Connectors/*.xcon`` walk via ``include_all_connectors=True`` or
``FLUENTCODER_INDEX_ALL_CONNECTORS=1``.

Incremental: unchanged source files reuse existing indexed rows via per-file
content fingerprints stored in `indexed_sources`. Re-imports that only reset
mtimes hit the stat fingerprint fast path and skip parsing entirely.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tecan_common.native_acceleration import (
    catalog_component_index_metadata as _native_catalog_component_index_metadata,
)
from tecan_common.native_acceleration import (
    catalog_content_fingerprints as _native_catalog_content_fingerprints,
)
from tecan_common.native_acceleration import (
    catalog_source_paths as _native_catalog_source_paths,
)
from tecan_common.native_acceleration import (
    catalog_stat_fingerprint as _native_catalog_stat_fingerprint,
)
from tecan_common.native_acceleration import (
    source_content_fingerprint as _native_source_content_fingerprint,
)
from tecan_common.performance import (
    finish_performance_marker,
    performance_marker,
    start_performance_marker,
)
from tecan_common.xml_compat import MAX_XML_BYTES, MAX_XML_DEPTH

from .catalog import open_index
from .inference import component_taxonomy, infer_category
from .paths import index_db_path_default, install_path_key
from .xcmp import (
    XcmpArrangement,
    XcmpComponent,
    XcmpPipettable,
    load_xcmp,
    load_xsit,
    load_xwsp,
)

DEFAULT_INSTALL_PATH = Path(r"C:\ProgramData\Tecan\VisionX\Database")
_HASH_CHUNK = 1024 * 1024


def install_path_default() -> Path:
    """Resolve the default FluentControl install path.

    Priority: `FLUENTCODER_FC_INSTALL` env var > hard-coded default.
    """
    env = os.environ.get("FLUENTCODER_FC_INSTALL")
    return Path(env) if env else DEFAULT_INSTALL_PATH


def _index_all_connectors_enabled(
    include_all_connectors: bool | None = None,
) -> bool:
    """True when the full ``Connectors/*.xcon`` tree should be walked."""
    if include_all_connectors is not None:
        return include_all_connectors
    return os.environ.get("FLUENTCODER_INDEX_ALL_CONNECTORS", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def build_index(
    install_path: Path | str | None = None,
    db_path: Path | str | None = None,
    *,
    include_all_connectors: bool | None = None,
) -> dict[str, int]:
    """Walk the install, parse, infer, write rows. Returns row counts.

    Counts dict keys: `components`, `workspaces`, `sites`, plus per-category.

    By default only connectors referenced by indexed ``.xsit`` files are stored.
    Pass ``include_all_connectors=True`` or set ``FLUENTCODER_INDEX_ALL_CONNECTORS=1``
    to walk ``SystemSpecific/Worktable/Connectors/*.xcon`` (14k+ on a full install).
    """
    install = Path(install_path) if install_path else install_path_default()
    db = Path(db_path) if db_path else index_db_path_default(install)
    install_key = install_path_key(install)
    index_all_connectors = _index_all_connectors_enabled(include_all_connectors)

    components_dir = install / "SystemSpecific" / "Worktable" / "Components"
    workspaces_dir = install / "SystemSpecific" / "Worktable" / "Workspaces"
    sites_dir = install / "SystemSpecific" / "Worktable" / "Sites"
    liquid_classes_dir = install / "SystemSpecific" / "LiquidClasses"

    if not components_dir.exists():
        raise FileNotFoundError(
            f"Components directory not found at {components_dir!s}. "
            f"Set FLUENTCODER_FC_INSTALL or pass install_path explicitly."
        )

    with performance_marker("catalog.install_stat_fingerprint"):
        stat_fingerprint = _install_stat_fingerprint(
            install,
            include_all_connectors=index_all_connectors,
        )

    with open_index(db) as conn:
        cache_check_stage = start_performance_marker("catalog.incremental_cache_check")
        install_row = conn.execute(
            "SELECT install_path, fingerprint FROM install WHERE install_path = ?",
            (str(install),),
        ).fetchone()
        if (
            install_row
            and install_row["fingerprint"] == stat_fingerprint
            and conn.execute(
                "SELECT COUNT(*) AS n FROM components WHERE install_key = ?",
                (install_key,),
            ).fetchone()["n"]
            > 0
        ):
            counts = _read_counts(conn, install_key)
            finish_performance_marker(cache_check_stage, cache_hit=True)
            return counts
        finish_performance_marker(cache_check_stage, cache_hit=False)

        existing_sources = _load_indexed_sources(conn, install_key)
        seen_paths: set[str] = set()
        with performance_marker("catalog.source_content_fingerprints"):
            content_fingerprints = _native_catalog_content_fingerprints(
                install, index_all_connectors
            )

        def content_fingerprint(
            path: Path, relative_path: str | None = None
        ) -> str:
            if relative_path is None:
                relative_path = _relative_install_path(path, install)
            if content_fingerprints is not None:
                fingerprint = content_fingerprints.get(relative_path)
                if fingerprint is not None:
                    return fingerprint
            return _source_content_fingerprint(path, install)

        existing_components = {
            row["guid"]: row["category"]
            for row in conn.execute(
                "SELECT guid, category FROM components WHERE install_key = ?",
                (install_key,),
            ).fetchall()
        }

        components_to_insert = []
        components_sources_to_insert = []
        component_candidates: list[tuple[Path, str, str]] = []

        component_stage = start_performance_marker("catalog.component_parse_inference_and_upsert")
        for path in sorted(components_dir.glob("*.xcmp"), key=lambda p: p.as_posix()):
            rel = _relative_install_path(path, install)
            seen_paths.add(rel)
            content_fp = content_fingerprint(path, rel)
            cached = existing_sources.get(rel)
            if (
                cached
                and cached["source_fingerprint"] == content_fp
                and cached["entity_table"] == "components"
            ) and cached["entity_key"] in existing_components:
                continue
            component_candidates.append((path, rel, content_fp))

        native_component_metadata = None
        if component_candidates:
            with performance_marker("catalog.component_native_metadata"):
                native_component_metadata = _native_catalog_component_index_metadata(
                    [str(path) for path, _, _ in component_candidates],
                    MAX_XML_BYTES,
                    MAX_XML_DEPTH,
                )
        resolved_components_dir = (
            Path(os.path.realpath(components_dir))
            if native_component_metadata is not None
            else components_dir
        )

        for candidate_index, (path, rel, content_fp) in enumerate(component_candidates):
            try:
                metadata = (
                    native_component_metadata[candidate_index]
                    if native_component_metadata is not None
                    else None
                )
                comp = (
                    _component_from_index_metadata(
                        path, metadata, resolved_components_dir
                    )
                    if metadata is not None
                    else load_xcmp(path)
                )
            except Exception:  # noqa: BLE001, S112  # malformed catalog input is skipped during indexing
                continue
            category = infer_category(comp)

            grid_x, grid_y = _component_grid(comp)
            dim = comp.dim_mm or (None, None, None)
            site_count = comp.arrangement.site_count if comp.arrangement else None
            functional_group, component_kind, component_subtype = component_taxonomy(
                comp.functional_group
            )

            components_to_insert.append(
                (
                    install_key,
                    comp.guid,
                    comp.name,
                    category,
                    str(comp.file_path),
                    grid_x,
                    grid_y,
                    dim[0],
                    dim[1],
                    dim[2],
                    site_count,
                    functional_group,
                    component_kind,
                    component_subtype,
                )
            )

            components_sources_to_insert.append(
                (
                    install_key,
                    rel,
                    content_fp,
                    "components",
                    comp.guid,
                )
            )

        if components_to_insert:
            conn.executemany(
                """INSERT OR REPLACE INTO components
                   (install_key, guid, name, category, file_path, grid_x, grid_y,
                    dim_x_mm, dim_y_mm, dim_z_mm, site_count,
                    functional_group, component_kind, component_subtype)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                components_to_insert,
            )
        if components_sources_to_insert:
            conn.executemany(
                """INSERT OR REPLACE INTO indexed_sources
                   (install_key, relative_path, source_fingerprint, entity_table, entity_key)
                   VALUES (?, ?, ?, ?, ?)""",
                components_sources_to_insert,
            )
        finish_performance_marker(
            component_stage,
            upsert_count=len(components_to_insert),
        )

        workspace_stage = start_performance_marker("catalog.workspace_parse_and_upsert")
        if workspaces_dir.exists():
            indexed_ws_guids = {
                row["guid"]
                for row in conn.execute(
                    "SELECT guid FROM workspaces WHERE install_key = ?", (install_key,)
                ).fetchall()
            }

            workspaces_to_insert = []
            workspaces_sources_to_insert = []

            for path in sorted(
                workspaces_dir.glob("*.xwsp"), key=lambda p: p.as_posix()
            ):
                rel = _relative_install_path(path, install)
                seen_paths.add(rel)
                content_fp = content_fingerprint(path)
                cached = existing_sources.get(rel)
                if (
                    cached
                    and cached["source_fingerprint"] == content_fp
                    and cached["entity_table"] == "workspaces"
                ) and cached["entity_key"] in indexed_ws_guids:
                    continue

                try:
                    ws = load_xwsp(path)
                except Exception:  # noqa: BLE001, S112  # malformed catalog input is skipped during indexing
                    continue
                workspaces_to_insert.append(
                    (install_key, ws.guid, ws.name, str(ws.file_path))
                )
                workspaces_sources_to_insert.append(
                    (
                        install_key,
                        rel,
                        content_fp,
                        "workspaces",
                        ws.guid,
                    )
                )

            if workspaces_to_insert:
                conn.executemany(
                    "INSERT OR REPLACE INTO workspaces (install_key, guid, name, file_path) VALUES (?, ?, ?, ?)",
                    workspaces_to_insert,
                )
            if workspaces_sources_to_insert:
                conn.executemany(
                    """INSERT OR REPLACE INTO indexed_sources
                       (install_key, relative_path, source_fingerprint, entity_table, entity_key)
                       VALUES (?, ?, ?, ?, ?)""",
                    workspaces_sources_to_insert,
                )

            workspace_count = conn.execute(
                "SELECT COUNT(*) AS n FROM workspaces WHERE install_key = ?",
                (install_key,),
            ).fetchone()["n"]
            indexed_workspace_count = conn.execute(
                "SELECT COUNT(*) AS n FROM indexed_sources "
                "WHERE install_key = ? AND entity_table = 'workspaces'",
                (install_key,),
            ).fetchone()["n"]
            if indexed_workspace_count and workspace_count != indexed_workspace_count:
                raise RuntimeError(
                    "Workspace index build collapsed parsed `.xwsp` files into fewer rows. "
                    "Check workspace GUID extraction for collisions."
                )
        finish_performance_marker(
            workspace_stage,
            upsert_count=len(workspaces_to_insert) if workspaces_dir.exists() else 0,
        )

        site_stage = start_performance_marker("catalog.site_path_indexing")
        if sites_dir.exists():
            existing_site_guids = {
                row["guid"]
                for row in conn.execute(
                    "SELECT guid FROM sites WHERE install_key = ?", (install_key,)
                ).fetchall()
            }

            sites_to_insert = []
            sites_sources_to_insert = []

            for path in sorted(sites_dir.glob("*.xsit"), key=lambda p: p.as_posix()):
                rel = _relative_install_path(path, install)
                seen_paths.add(rel)
                content_fp = content_fingerprint(path)
                cached = existing_sources.get(rel)
                guid = path.stem
                if (
                    cached
                    and cached["source_fingerprint"] == content_fp
                    and cached["entity_table"] == "sites"
                ) and cached["entity_key"] in existing_site_guids:
                    continue

                sites_to_insert.append((install_key, guid, str(path)))
                sites_sources_to_insert.append(
                    (
                        install_key,
                        rel,
                        content_fp,
                        "sites",
                        guid,
                    )
                )

            if sites_to_insert:
                conn.executemany(
                    "INSERT OR REPLACE INTO sites (install_key, guid, file_path) VALUES (?, ?, ?)",
                    sites_to_insert,
                )
            if sites_sources_to_insert:
                conn.executemany(
                    """INSERT OR REPLACE INTO indexed_sources
                       (install_key, relative_path, source_fingerprint, entity_table, entity_key)
                       VALUES (?, ?, ?, ?, ?)""",
                    sites_sources_to_insert,
                )
        finish_performance_marker(
            site_stage,
            upsert_count=len(sites_to_insert) if sites_dir.exists() else 0,
        )

        connector_stage = start_performance_marker("catalog.connector_reference_resolution")
        connectors_dir = install / "SystemSpecific" / "Worktable" / "Connectors"
        if connectors_dir.exists():
            if index_all_connectors:
                _index_all_connectors(
                    conn,
                    install=install,
                    install_key=install_key,
                    connectors_dir=connectors_dir,
                    seen_paths=seen_paths,
                    existing_sources=existing_sources,
                    content_fingerprints=content_fingerprints,
                )
            elif sites_dir.exists():
                _index_site_referenced_connectors(
                    conn,
                    install=install,
                    install_key=install_key,
                    sites_dir=sites_dir,
                    connectors_dir=connectors_dir,
                    seen_paths=seen_paths,
                    existing_sources=existing_sources,
                    content_fingerprints=content_fingerprints,
                )
        finish_performance_marker(connector_stage)

        liquid_class_stage = start_performance_marker("catalog.liquid_class_parse_and_upsert")
        if liquid_classes_dir.exists():
            from .xlqc import load_xlqc

            known_liquid_classes = {
                row["guid"]
                for row in conn.execute(
                    "SELECT guid FROM liquid_classes WHERE install_key = ?",
                    (install_key,),
                ).fetchall()
            }

            liquid_classes_to_insert = []
            liquid_classes_sources_to_insert = []

            for path in sorted(
                liquid_classes_dir.glob("*.xlqc"), key=lambda p: p.as_posix()
            ):
                rel = _relative_install_path(path, install)
                seen_paths.add(rel)
                content_fp = content_fingerprint(path)
                cached = existing_sources.get(rel)
                if (
                    cached
                    and cached["source_fingerprint"] == content_fp
                    and cached["entity_table"] == "liquid_classes"
                ) and cached["entity_key"] in known_liquid_classes:
                    continue

                try:
                    lc = load_xlqc(path)
                except Exception:  # noqa: BLE001, S112  # malformed catalog input is skipped during indexing
                    continue
                liquid_classes_to_insert.append(
                    (
                        install_key,
                        lc.guid,
                        lc.name,
                        lc.head,
                        json.dumps(list(lc.supported_heads)),
                        str(lc.file_path),
                    )
                )
                liquid_classes_sources_to_insert.append(
                    (
                        install_key,
                        rel,
                        content_fp,
                        "liquid_classes",
                        lc.guid,
                    )
                )

            if liquid_classes_to_insert:
                conn.executemany(
                    "INSERT OR REPLACE INTO liquid_classes "
                    "(install_key, guid, name, head, supported_heads, file_path) VALUES (?, ?, ?, ?, ?, ?)",
                    liquid_classes_to_insert,
                )
            if liquid_classes_sources_to_insert:
                conn.executemany(
                    """INSERT OR REPLACE INTO indexed_sources
                       (install_key, relative_path, source_fingerprint, entity_table, entity_key)
                       VALUES (?, ?, ?, ?, ?)""",
                    liquid_classes_sources_to_insert,
                )
        finish_performance_marker(
            liquid_class_stage,
            upsert_count=len(liquid_classes_to_insert) if liquid_classes_dir.exists() else 0,
        )

        cleanup_stage = start_performance_marker("catalog.stale_source_cleanup_and_commit")
        _purge_stale_sources(conn, seen_paths, install_key)

        conn.execute(
            "INSERT OR REPLACE INTO install (install_path, install_key, fingerprint, built_at) "
            "VALUES (?, ?, ?, ?)",
            (
                str(install),
                install_key,
                stat_fingerprint,
                datetime.now(UTC).isoformat(timespec="seconds"),
            ),
        )
        conn.commit()
        finish_performance_marker(cleanup_stage, indexed_source_count=len(seen_paths))
        with performance_marker("catalog.final_count_queries"):
            counts = _read_counts(conn, install_key)
        return counts


def index_connector_paths(
    paths: list[Path | str],
    *,
    install_path: Path | str | None = None,
    db_path: Path | str | None = None,
) -> int:
    """Parse and upsert explicit ``.xcon`` paths into the connectors table.

    Use this for targeted connector indexing without walking the full install
    connector tree (~14k files).
    """
    from .xcon import load_xcon

    install = Path(install_path) if install_path else install_path_default()
    db = Path(db_path) if db_path else index_db_path_default(install)
    install_key = install_path_key(install)
    indexed = 0

    with open_index(db) as conn:
        for raw in paths:
            path = Path(raw).resolve()
            if not path.exists():
                continue
            try:
                connector = load_xcon(path)
            except Exception:  # noqa: BLE001, S112  # malformed catalog input is skipped during indexing
                continue
            try:
                rel = _relative_install_path(path, install)
                content_fp = _source_content_fingerprint(path, install)
            except ValueError:
                rel = path.name
                content_fp = ""
            conn.execute(
                """INSERT OR REPLACE INTO connectors
                   (install_key, guid, name, component_guid, site_guid, is_default, file_path)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    install_key,
                    connector.guid,
                    connector.name,
                    connector.component_guid,
                    connector.site_guid,
                    int(connector.is_default),
                    str(connector.file_path),
                ),
            )
            if content_fp:
                _upsert_indexed_source(
                    conn,
                    install_key=install_key,
                    relative_path=rel,
                    source_fingerprint=content_fp,
                    entity_table="connectors",
                    entity_key=connector.guid,
                )
            indexed += 1
        conn.commit()
    return indexed


def _index_connector_file(
    conn,
    *,
    install: Path,
    install_key: str,
    path: Path,
    seen_paths: set[str],
    existing_sources: dict[str, dict[str, str]],
    content_fingerprints: dict[str, str] | None = None,
) -> None:
    """Parse and upsert one ``.xcon`` connector file when changed or missing."""
    from .xcon import load_xcon

    rel = _relative_install_path(path, install)
    seen_paths.add(rel)
    content_fp = (
        content_fingerprints[rel]
        if content_fingerprints is not None and rel in content_fingerprints
        else _source_content_fingerprint(path, install)
    )
    cached = existing_sources.get(rel)
    if (
        cached
        and cached["source_fingerprint"] == content_fp
        and cached["entity_table"] == "connectors"
    ) and conn.execute(
        "SELECT 1 FROM connectors WHERE install_key = ? AND guid = ?",
        (install_key, cached["entity_key"]),
    ).fetchone():
        return
    try:
        connector = load_xcon(path)
    except Exception:  # noqa: BLE001  # optional catalog input/query failure yields no index data
        return
    conn.execute(
        """INSERT OR REPLACE INTO connectors
           (install_key, guid, name, component_guid, site_guid, is_default, file_path)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            install_key,
            connector.guid,
            connector.name,
            connector.component_guid,
            connector.site_guid,
            int(connector.is_default),
            str(connector.file_path),
        ),
    )
    _upsert_indexed_source(
        conn,
        install_key=install_key,
        relative_path=rel,
        source_fingerprint=content_fp,
        entity_table="connectors",
        entity_key=connector.guid,
    )


def _index_site_referenced_connectors(
    conn,
    *,
    install: Path,
    install_key: str,
    sites_dir: Path,
    connectors_dir: Path,
    seen_paths: set[str],
    existing_sources: dict[str, dict[str, str]],
    content_fingerprints: dict[str, str] | None = None,
) -> None:
    """Index only connectors referenced by indexed site definitions."""
    connector_guids: set[str] = set()
    for path in sorted(sites_dir.glob("*.xsit"), key=lambda item: item.as_posix()):
        try:
            site = load_xsit(path)
        except Exception:  # noqa: BLE001, S112  # malformed catalog input is skipped during indexing
            continue
        connector_guids.update(site.connector_guids)

    for connector_guid in sorted(connector_guids):
        path = connectors_dir / f"{connector_guid}.xcon"
        if not path.exists():
            continue
        _index_connector_file(
            conn,
            install=install,
            install_key=install_key,
            path=path,
            seen_paths=seen_paths,
            existing_sources=existing_sources,
            content_fingerprints=content_fingerprints,
        )


def _index_all_connectors(
    conn,
    *,
    install: Path,
    install_key: str,
    connectors_dir: Path,
    seen_paths: set[str],
    existing_sources: dict[str, dict[str, str]],
    content_fingerprints: dict[str, str] | None = None,
) -> None:
    """Walk every ``.xcon`` under the install connectors directory."""
    for path in sorted(connectors_dir.glob("*.xcon"), key=lambda item: item.as_posix()):
        _index_connector_file(
            conn,
            install=install,
            install_key=install_key,
            path=path,
            seen_paths=seen_paths,
            existing_sources=existing_sources,
            content_fingerprints=content_fingerprints,
        )


def _component_from_index_metadata(
    path: Path,
    metadata: dict[str, Any],
    resolved_components_dir: Path,
) -> XcmpComponent:
    """Build the minimal component view consumed by catalog indexing policies."""
    first_axis_values: dict[str, str] = {}
    for axis, value in metadata["dimension_axes"]:
        first_axis_values.setdefault(axis, value)
    try:
        dim_mm = (
            float(first_axis_values["X"]),
            float(first_axis_values["Y"]),
            float(first_axis_values["Z"]),
        )
    except (KeyError, ValueError):
        dim_mm = None

    arrangement = None
    site_values = metadata["arrangement_site_counts"]
    if site_values is not None:
        sites_in_x = _metadata_integer(site_values[0]) or 0
        sites_in_y = _metadata_integer(site_values[1]) or 0
        sites_in_z = _metadata_integer(site_values[2]) or 0
        if sites_in_x != 0 or sites_in_y != 0 or sites_in_z != 0:
            arrangement = XcmpArrangement(
                sites_in_x=sites_in_x,
                sites_in_y=sites_in_y,
                sites_in_z=sites_in_z,
                site_spacing_mm=(0.0, 0.0, 0.0),
                position_in_parent_mm=(0.0, 0.0, 0.0),
            )

    pipettable = None
    well_values = metadata["pipettable_wells"]
    if well_values is not None:
        x_wells = _metadata_integer(well_values[0])
        y_wells = _metadata_integer(well_values[1])
        if x_wells and y_wells:
            pipettable = XcmpPipettable(
                x_wells=x_wells,
                y_wells=y_wells,
                x_spacing_mm=0.0,
                y_spacing_mm=0.0,
                first_well_mm=(0.0, 0.0, 0.0),
            )

    file_path = (
        Path(os.path.realpath(path))
        if path.is_symlink()
        else resolved_components_dir / path.name
    )
    return XcmpComponent(
        guid=metadata["guid"] or path.stem,
        name=metadata["name"] or path.stem,
        file_path=file_path,
        dim_mm=dim_mm,
        functional_group=metadata["functional_group"],
        arrangement=arrangement,
        pipettable=pipettable,
    )


def _metadata_integer(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _component_grid(comp) -> tuple[int | None, int | None]:
    """Pick the most useful (rows, cols) grid for a component.

    For pipettable labware (plates, tip boxes), use the well grid.
    For carriers without a well grid, use the arrangement site grid.
    """
    if comp.pipettable is not None:
        return comp.pipettable.x_wells, comp.pipettable.y_wells
    if comp.arrangement is not None:
        return comp.arrangement.sites_in_x, comp.arrangement.sites_in_y
    return None, None


def _relative_install_path(path: Path, install: Path) -> str:
    path_text = path.as_posix()
    install_text = install.as_posix()
    if path_text == install_text:
        return "."
    prefix = "" if install_text == "." else f"{install_text.rstrip('/')}/"
    if path_text.startswith(prefix):
        return path_text[len(prefix) :]
    return path.relative_to(install).as_posix()


def _source_content_fingerprint(path: Path, install: Path) -> str:
    """Content hash for one catalog source file (path + size + bytes)."""
    native_fingerprint = _native_source_content_fingerprint(path, install)
    if native_fingerprint is not None:
        return native_fingerprint
    digest = hashlib.sha256()
    digest.update(b"fluentcoder.catalog.content.v1")
    digest.update(_relative_install_path(path, install).encode("utf-8"))
    digest.update(str(path.stat().st_size).encode("utf-8"))
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_HASH_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _install_stat_fingerprint(
    install: Path,
    *,
    include_all_connectors: bool = False,
) -> str:
    """Cheap stat-only fingerprint for the whole install tree.

    Uses relative path + size (not mtime) so re-extracting an unchanged ZEIA
    still matches the indexed install.
    """
    native_fingerprint = _native_catalog_stat_fingerprint(
        install, include_all_connectors
    )
    if native_fingerprint is not None:
        return native_fingerprint
    digest = hashlib.sha256()
    digest.update(b"fluentcoder.install.stat.v1")
    digest.update(b"connectors:all" if include_all_connectors else b"connectors:site")
    for rel_path in _catalog_source_paths(
        install,
        include_all_connectors=include_all_connectors,
    ):
        path = install / rel_path
        try:
            digest.update(rel_path.encode("utf-8"))
            digest.update(str(path.stat().st_size).encode("utf-8"))
        except OSError:
            continue
    return digest.hexdigest()


def _catalog_source_paths(
    install: Path,
    *,
    include_all_connectors: bool = False,
) -> list[str]:
    native_paths = _native_catalog_source_paths(install, include_all_connectors)
    if native_paths is not None:
        return native_paths
    paths: list[str] = []
    for subdir, pattern in (
        ("SystemSpecific/Worktable/Components", "*.xcmp"),
        ("SystemSpecific/Worktable/Workspaces", "*.xwsp"),
        ("SystemSpecific/Worktable/Sites", "*.xsit"),
        ("SystemSpecific/LiquidClasses", "*.xlqc"),
    ):
        directory = install / subdir.replace("/", os.sep)
        if not directory.exists():
            continue
        for path in sorted(directory.glob(pattern), key=lambda item: item.as_posix()):
            paths.append(path.relative_to(install).as_posix())
    if include_all_connectors:
        connectors_dir = install / "SystemSpecific" / "Worktable" / "Connectors"
        if connectors_dir.exists():
            for path in sorted(
                connectors_dir.glob("*.xcon"), key=lambda item: item.as_posix()
            ):
                paths.append(path.relative_to(install).as_posix())
    return paths


def _load_indexed_sources(conn, install_key: str) -> dict[str, dict[str, str]]:
    try:
        rows = conn.execute(
            "SELECT relative_path, source_fingerprint, entity_table, entity_key "
            "FROM indexed_sources WHERE install_key = ?",
            (install_key,),
        ).fetchall()
    except Exception:  # noqa: BLE001  # unavailable install metadata yields no cached index
        return {}
    return {
        str(row["relative_path"]): {
            "source_fingerprint": str(row["source_fingerprint"]),
            "entity_table": str(row["entity_table"]),
            "entity_key": str(row["entity_key"]),
        }
        for row in rows
    }


def _upsert_indexed_source(
    conn,
    *,
    install_key: str,
    relative_path: str,
    source_fingerprint: str,
    entity_table: str,
    entity_key: str,
) -> None:
    conn.execute(
        """INSERT OR REPLACE INTO indexed_sources
           (install_key, relative_path, source_fingerprint, entity_table, entity_key)
           VALUES (?, ?, ?, ?, ?)""",
        (install_key, relative_path, source_fingerprint, entity_table, entity_key),
    )


def _purge_stale_sources(conn, seen_paths: set[str], install_key: str) -> None:
    rows = conn.execute(
        "SELECT relative_path, entity_table, entity_key FROM indexed_sources "
        "WHERE install_key = ?",
        (install_key,),
    ).fetchall()

    stale_paths: list[tuple[str, str]] = []
    table_to_keys: dict[str, list[tuple[str, str]]] = {}

    for row in rows:
        rel = str(row["relative_path"])
        if rel in seen_paths:
            continue
        table = str(row["entity_table"])
        key = str(row["entity_key"])

        stale_paths.append((install_key, rel))
        if table not in table_to_keys:
            table_to_keys[table] = []
        table_to_keys[table].append((install_key, key))

    for table, keys in table_to_keys.items():
        escaped_table = '"' + table.replace('"', '""') + '"'
        conn.executemany(
            f"DELETE FROM {escaped_table} WHERE install_key = ? AND guid = ?",
            keys,
        )

    if stale_paths:
        conn.executemany(
            "DELETE FROM indexed_sources WHERE install_key = ? AND relative_path = ?",
            stale_paths,
        )


def _read_counts(conn, install_key: str) -> dict[str, int]:
    counts: dict[str, int] = {
        "components": int(
            conn.execute(
                "SELECT COUNT(*) AS n FROM components WHERE install_key = ?",
                (install_key,),
            ).fetchone()["n"]
        ),
        "workspaces": int(
            conn.execute(
                "SELECT COUNT(*) AS n FROM workspaces WHERE install_key = ?",
                (install_key,),
            ).fetchone()["n"]
        ),
        "sites": int(
            conn.execute(
                "SELECT COUNT(*) AS n FROM sites WHERE install_key = ?",
                (install_key,),
            ).fetchone()["n"]
        ),
        "liquid_classes": int(
            conn.execute(
                "SELECT COUNT(*) AS n FROM liquid_classes WHERE install_key = ?",
                (install_key,),
            ).fetchone()["n"]
        ),
        "connectors": int(
            conn.execute(
                "SELECT COUNT(*) AS n FROM connectors WHERE install_key = ?",
                (install_key,),
            ).fetchone()["n"]
        ),
    }
    for row in conn.execute(
        "SELECT category, COUNT(*) AS n FROM components "
        "WHERE install_key = ? GROUP BY category",
        (install_key,),
    ).fetchall():
        counts[str(row["category"])] = int(row["n"])
    return counts


def _install_fingerprint(install: Path) -> str:
    """Backward-compatible alias for the install stat fingerprint."""
    return _install_stat_fingerprint(install)


def fingerprint_matches(
    install_path: Path | str | None = None,
    db_path: Path | str | None = None,
    *,
    include_all_connectors: bool | None = None,
) -> bool:
    """True iff the on-disk install fingerprint matches the indexed one."""
    from .catalog import install_info  # local import to avoid cycles

    install = Path(install_path) if install_path else install_path_default()
    info = install_info(db_path=db_path)
    if not info:
        return False
    if info["install_path"] != str(install):
        return False
    try:
        return info["fingerprint"] == _install_stat_fingerprint(
            install,
            include_all_connectors=_index_all_connectors_enabled(
                include_all_connectors
            ),
        )
    except FileNotFoundError:
        return False
