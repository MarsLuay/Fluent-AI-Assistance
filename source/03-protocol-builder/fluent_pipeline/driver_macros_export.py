"""Build ``driver_macros.json`` and adjacent driver-command contracts.

``tecan.driver_macros.v1`` remains the shallow capability inventory keyed by
macro/module/kind for existing consumers. Per-usage ExecutionSettings and
``~Variable~`` contracts live in the adjacent
``tecan.driver_command_contracts.v1`` artifact so incompatible usages are not
collapsed.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from fluentcoder.ir.driver_recovery import parse_driver_recovery_policy
from tecan_common.native_acceleration import (
    ascii_case_insensitive_substring_match_groups as _native_ascii_substring_match_groups,
)
from tecan_common.native_acceleration import (
    xml_clean_text as _native_xml_clean_text,
)
from tecan_common.native_acceleration import (
    xml_first_direct_child_by_name as _native_xml_first_direct_child_by_name,
)
from tecan_common.native_acceleration import (
    xml_local_name as _native_xml_local_name,
)

from . import xml_compat as ET
from .external_commands import (
    ambiguity_groups_for_contracts,
    build_driver_usage_contracts,
)
from .runner import write_json

DRIVER_MACROS_SCHEMA_VERSION = "tecan.driver_macros.v1"
DRIVER_MACROS_FILENAME = "driver_macros.json"
DRIVER_COMMAND_CONTRACTS_SCHEMA_VERSION = "tecan.driver_command_contracts.v1"
DRIVER_COMMAND_CONTRACTS_FILENAME = "driver_command_contracts.json"
_MACRO_TAGS = frozenset({"legacydrivermacro", "applicationdrivermacro"})
_DRIVER_OBJECT_HINTS = frozenset(
    {
        "applicationdriver",
        "legacydriver",
        "applicationdrivermacro",
        "legacydrivermacro",
    }
)


def build_driver_macros_catalog(
    *,
    manifest: Mapping[str, Any] | None = None,
    context_root: Path | str | None = None,
    source: str = "zeia_scripts",
    max_xml_bytes: int = 4 * 1024 * 1024,
) -> dict[str, Any]:
    """Mine macro_name / module_name pairs from scripts and optional DataStore objects."""
    entries_by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
    errors: list[dict[str, str]] = []

    for path in _script_paths(manifest, context_root):
        try:
            for entry in _macros_from_xscr(path, max_xml_bytes=max_xml_bytes):
                key = _macro_catalog_key(entry)
                if not key[0]:
                    continue
                entries_by_key.setdefault(key, entry)
        except Exception as exc:  # noqa: BLE001
            errors.append({"path": str(path), "error": str(exc)})

    for path in _driver_object_paths(manifest, context_root):
        try:
            for entry in _macros_from_driver_object(path, max_xml_bytes=max_xml_bytes):
                key = _macro_catalog_key(entry)
                if not key[0]:
                    continue
                entries_by_key.setdefault(key, entry)
        except Exception as exc:  # noqa: BLE001
            errors.append({"path": str(path), "error": str(exc)})

    entries = sorted(
        entries_by_key.values(),
        key=lambda item: (
            str(item.get("macro_name") or "").casefold(),
            str(item.get("module_name") or "").casefold(),
            str(item.get("macro_kind") or ""),
        ),
    )
    catalog: dict[str, Any] = {
        "schema_version": DRIVER_MACROS_SCHEMA_VERSION,
        "source": source,
        "entry_count": len(entries),
        "entries": entries,
    }
    if errors:
        catalog["parse_errors"] = errors[:50]
        catalog["parse_error_count"] = len(errors)
    return catalog


def build_driver_command_contracts(
    *,
    manifest: Mapping[str, Any] | None = None,
    context_root: Path | str | None = None,
    source: str = "zeia_scripts",
    max_xml_bytes: int = 4 * 1024 * 1024,
) -> dict[str, Any]:
    """Build per-usage driver contracts plus DataStore-only inventory evidence."""
    root = Path(context_root).expanduser() if context_root else None
    usages = build_driver_usage_contracts(manifest, context_root=root)
    for usage in usages:
        usage["source_kind"] = "script_usage"

    datastore_inventory: list[dict[str, Any]] = []
    seen_inventory: set[tuple[str, str, str]] = set()
    errors: list[dict[str, str]] = []
    for path in _driver_object_paths(manifest, context_root):
        try:
            for entry in _macros_from_driver_object(path, max_xml_bytes=max_xml_bytes):
                key = (
                    str(entry.get("macro_name") or "").casefold(),
                    str(entry.get("module_name") or "").casefold(),
                    str(entry.get("macro_kind") or "").casefold(),
                )
                if not key[0] or key in seen_inventory:
                    continue
                seen_inventory.add(key)
                datastore_inventory.append(
                    {
                        "macro_name": entry.get("macro_name"),
                        "module_name": entry.get("module_name"),
                        "macro_kind": entry.get("macro_kind"),
                        "source_kind": "datastore_inventory",
                        "source_path": Path(str(entry.get("source_path") or "")).name,
                        "executable": False,
                    }
                )
        except Exception as exc:  # noqa: BLE001
            errors.append({"path": str(path), "error": str(exc)})

    datastore_inventory.sort(
        key=lambda item: (
            str(item.get("macro_name") or "").casefold(),
            str(item.get("module_name") or "").casefold(),
            str(item.get("macro_kind") or ""),
        )
    )
    catalog: dict[str, Any] = {
        "schema_version": DRIVER_COMMAND_CONTRACTS_SCHEMA_VERSION,
        "source": source,
        "usage_count": len(usages),
        "usages": usages,
        "ambiguity_groups": ambiguity_groups_for_contracts(usages),
        "datastore_inventory_count": len(datastore_inventory),
        "datastore_inventory": datastore_inventory,
    }
    if errors:
        catalog["parse_errors"] = errors[:50]
        catalog["parse_error_count"] = len(errors)
    return catalog


def write_driver_macros_catalog(
    destination: Path,
    *,
    manifest: Mapping[str, Any] | None = None,
    context_root: Path | str | None = None,
    source: str = "zeia_scripts",
) -> Path | None:
    """Write ``driver_macros.json``. Empty catalog still writes (soft inventory)."""
    catalog = build_driver_macros_catalog(
        manifest=manifest,
        context_root=context_root or Path(destination).parent,
        source=source,
    )
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    write_json(destination, catalog)
    return destination


def write_driver_command_contracts(
    destination: Path,
    *,
    manifest: Mapping[str, Any] | None = None,
    context_root: Path | str | None = None,
    source: str = "zeia_scripts",
) -> Path | None:
    """Write adjacent ``driver_command_contracts.json`` (soft-empty OK)."""
    catalog = build_driver_command_contracts(
        manifest=manifest,
        context_root=context_root or Path(destination).parent,
        source=source,
    )
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    write_json(destination, catalog)
    return destination


def write_driver_macros_for_context(
    context_root: Path,
    manifest: Mapping[str, Any] | None = None,
) -> Path | None:
    root = Path(context_root)
    written = write_driver_macros_catalog(
        root / DRIVER_MACROS_FILENAME,
        manifest=manifest,
        context_root=root,
        source="zeia_scripts",
    )
    write_driver_command_contracts(
        root / DRIVER_COMMAND_CONTRACTS_FILENAME,
        manifest=manifest,
        context_root=root,
        source="zeia_scripts",
    )
    return written


def load_driver_macros_catalog(path: Path | None) -> dict[str, Any] | None:
    if path is None or not Path(path).is_file():
        return None
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def load_driver_command_contracts(path: Path | None) -> dict[str, Any] | None:
    if path is None or not Path(path).is_file():
        return None
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _macros_from_xscr(path: Path, *, max_xml_bytes: int) -> list[dict[str, Any]]:
    data = path.read_bytes()
    if len(data) > max_xml_bytes:
        raise ValueError(f"xscr exceeds max_xml_bytes ({len(data)} > {max_xml_bytes})")
    root = ET.fromstring(data.decode("utf-8", errors="replace"), max_bytes=max_xml_bytes)
    rows: list[dict[str, Any]] = []
    for elem in root.iter():
        if not isinstance(elem.tag, str):
            continue
        local = _local_name(elem.tag)
        if local.casefold() not in _MACRO_TAGS:
            continue
        macro_name = str(elem.attrib.get("Name") or "").strip()
        module_name = str(elem.attrib.get("ModuleName") or "").strip()
        if not macro_name:
            continue
        kind = "legacy" if local.casefold() == "legacydrivermacro" else "application"
        recovery_policy = parse_driver_recovery_policy(elem)
        rows.append(
            _clean(
                {
                    "macro_name": macro_name,
                    "module_name": module_name or None,
                    "macro_kind": kind,
                    "source_kind": "script",
                    "source_path": str(path),
                    "recovery_policy": (
                        recovery_policy.as_dict() if recovery_policy is not None else None
                    ),
                }
            )
        )
    return rows


def _macros_from_driver_object(path: Path, *, max_xml_bytes: int) -> list[dict[str, Any]]:
    data = path.read_bytes()
    if len(data) > max_xml_bytes:
        raise ValueError(f"driver object exceeds max_xml_bytes ({len(data)} > {max_xml_bytes})")
    root = ET.fromstring(data.decode("utf-8", errors="replace"), max_bytes=max_xml_bytes)
    rows: list[dict[str, Any]] = []
    for elem in root.iter():
        if not isinstance(elem.tag, str):
            continue
        local = _local_name(elem.tag)
        lowered = local.casefold()
        if lowered not in _MACRO_TAGS and "macro" not in lowered:
            continue
        macro_name = str(elem.attrib.get("Name") or _child_text(elem, "Name") or "").strip()
        module_name = str(
            elem.attrib.get("ModuleName") or _child_text(elem, "ModuleName") or ""
        ).strip()
        if not macro_name:
            continue
        kind = "legacy" if "legacy" in lowered else "application"
        recovery_policy = parse_driver_recovery_policy(elem)
        rows.append(
            _clean(
                {
                    "macro_name": macro_name,
                    "module_name": module_name or None,
                    "macro_kind": kind,
                    "source_kind": "datastore_object",
                    "source_path": str(path),
                    "recovery_policy": (
                        recovery_policy.as_dict() if recovery_policy is not None else None
                    ),
                }
            )
        )
    return rows


def _script_paths(
    manifest: Mapping[str, Any] | None,
    context_root: Path | str | None,
) -> list[Path]:
    paths: list[Path] = []
    seen: set[str] = set()
    for script in (manifest or {}).get("scripts") or [] if isinstance(manifest, Mapping) else []:
        if not isinstance(script, Mapping):
            continue
        path = _resolve_manifest_path(manifest, script)
        if path is None or not path.is_file() or path.suffix.lower() != ".xscr":
            continue
        key = str(path.resolve())
        if key in seen:
            continue
        seen.add(key)
        paths.append(path)
    if paths:
        return paths
    root = Path(context_root).expanduser() if context_root else None
    if root is None or not root.is_dir():
        return []
    for search in (root / "extracted", root):
        if not search.is_dir():
            continue
        for path in sorted(search.rglob("*.xscr")):
            key = str(path.resolve())
            if key in seen:
                continue
            seen.add(key)
            paths.append(path)
    return paths


def _driver_object_paths(
    manifest: Mapping[str, Any] | None,
    context_root: Path | str | None,
) -> list[Path]:
    paths: list[Path] = []
    seen: set[str] = set()
    for item in (manifest or {}).get("objects") or [] if isinstance(manifest, Mapping) else []:
        if not isinstance(item, Mapping):
            continue
        kind = str(item.get("kind") or "").casefold()
        entry = str(item.get("entry") or item.get("extracted_path") or "")
        haystack_source = f"{kind} {entry}"
        native_match = _native_ascii_substring_match_groups(
            [haystack_source], [tuple(_DRIVER_OBJECT_HINTS)]
        )
        if native_match is None:
            has_driver_hint = any(
                hint in haystack_source.casefold() for hint in _DRIVER_OBJECT_HINTS
            )
        else:
            has_driver_hint = native_match[0]
        if not has_driver_hint:
            continue
        path = _resolve_manifest_path(manifest, item)
        if path is None or not path.is_file():
            continue
        key = str(path.resolve())
        if key in seen:
            continue
        seen.add(key)
        paths.append(path)
    root = Path(context_root).expanduser() if context_root else None
    if root is None:
        return paths
    for search in (root / "extracted", root):
        if not search.is_dir():
            continue
        for folder_name in ("ApplicationDrivers", "Drivers", "LegacyDrivers"):
            for folder in search.glob(f"**/{folder_name}"):
                if not folder.is_dir():
                    continue
                for path in sorted(folder.rglob("*")):
                    if not path.is_file() or path.suffix.lower() not in {".xml", ".xdrv", ".adrv"}:
                        continue
                    key = str(path.resolve())
                    if key in seen:
                        continue
                    seen.add(key)
                    paths.append(path)
    return paths


def _resolve_manifest_path(
    manifest: Mapping[str, Any] | None,
    item: Mapping[str, Any],
) -> Path | None:
    raw = str(item.get("extracted_path") or item.get("context_extracted_path") or item.get("entry") or "")
    if not raw:
        return None
    path = Path(raw.replace("\\", "/"))
    if path.is_file():
        return path
    if not isinstance(manifest, Mapping):
        return None
    extracted_dir = Path(str(manifest.get("extracted_dir") or "")).expanduser()
    root = Path(str(manifest.get("root") or "")).expanduser()
    for base in (extracted_dir, root):
        if base and (base / path).is_file():
            return base / path
    return None


def _local_name(tag: str) -> str:
    native = _native_xml_local_name(tag)
    if native is not None:
        return native
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _text(elem: ET.Element | None) -> str:
    if elem is None or elem.text is None:
        return ""
    value = _native_xml_clean_text(elem.text)
    return value if value is not None else elem.text.strip()


def _child_text(elem: ET.Element | None, local_name: str) -> str:
    if elem is None:
        return ""
    selection = _native_xml_first_direct_child_by_name(elem, local_name, ET.Element)
    if selection is not None:
        _, child = selection
        return _text(child)
    for child in list(elem):
        if isinstance(child.tag, str) and _local_name(child.tag) == local_name:
            return _text(child)
    return ""


def _macro_catalog_key(entry: Mapping[str, Any]) -> tuple[str, str, str, str]:
    return (
        str(entry.get("macro_name") or "").casefold(),
        str(entry.get("module_name") or "").casefold(),
        str(entry.get("macro_kind") or "").casefold(),
        json.dumps(entry.get("recovery_policy"), sort_keys=True),
    )


def _clean(payload: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in payload.items() if value not in (None, "", [], {})}
