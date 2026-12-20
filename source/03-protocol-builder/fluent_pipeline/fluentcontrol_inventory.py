"""Local FluentControl datastore inventory for import-safe packaging.

Builds ``(ObjectSubfolderPath\\ObjectName) -> [guid, ...]`` maps from
UserSpecific ``.xscr`` files, collision preflight, subroutine GUID rewrite
helpers, and TARGET_PREREQ checks against SystemSpecific libraries.

See ready-to-import dump ``INCORPORATION_MAP.md`` (method-source collect).
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from tecan_common.native_acceleration import (
    ascii_casefold_trim as _native_ascii_casefold_trim,
)
from tecan_common.native_acceleration import (
    collapse_ascii_whitespace as _native_collapse_ascii_whitespace,
)

_GUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_REFERENCE_RE = re.compile(
    rb"<Reference>\s*<Guid>([^<]+)</Guid>\s*<TypeId>([^<]+)</TypeId>\s*"
    rb"<ObjectName>([^<]*)</ObjectName>\s*</Reference>",
    re.DOTALL,
)


def normalize_script_folder(value: Any) -> str:
    return str(value or "").strip().strip("\\/")


def _casefold_key(value: str) -> str:
    if type(value) is str and value.strip() == value:
        native = _native_ascii_casefold_trim(value)
        if native is not None:
            return native
    return value.casefold()


def inventory_key(folder: str, object_name: str) -> str:
    folder_part = normalize_script_folder(folder)
    name = str(object_name or "").strip()
    if folder_part:
        return f"{folder_part}\\{name}"
    return name


def fluentcontrol_userspecific_dirs() -> list[Path]:
    override = str(os.environ.get("TECAN_VISIONX_USERSPECIFIC") or "").strip()
    candidates: list[Path] = []
    if override:
        candidates.append(Path(override))
    program_data = str(os.environ.get("ProgramData") or r"C:\ProgramData").strip()
    candidates.append(Path(program_data) / "Tecan" / "VisionX" / "DataBase" / "UserSpecific")
    return candidates


def fluentcontrol_systemspecific_dirs() -> list[Path]:
    override = str(os.environ.get("TECAN_VISIONX_SYSTEMSPECIFIC") or "").strip()
    candidates: list[Path] = []
    if override:
        candidates.append(Path(override))
    # Sibling of UserSpecific override
    user_override = str(os.environ.get("TECAN_VISIONX_USERSPECIFIC") or "").strip()
    if user_override:
        parent = Path(user_override).parent
        sibling = parent / "DataBase_SystemSpecific"
        if sibling.is_dir():
            candidates.append(sibling)
        # live layout: .../DataBase/UserSpecific -> .../DataBase/SystemSpecific
        if _casefold_key(Path(user_override).name) == "userspecific":
            candidates.append(Path(user_override).parent / "SystemSpecific")
    program_data = str(os.environ.get("ProgramData") or r"C:\ProgramData").strip()
    candidates.append(Path(program_data) / "Tecan" / "VisionX" / "DataBase" / "SystemSpecific")
    return candidates


def _first_xml_text(text: str, name: str) -> str:
    match = re.search(rf"<{re.escape(name)}>(.*?)</{re.escape(name)}>", text, flags=re.DOTALL)
    if not match:
        return ""
    raw = match.group(1)
    native = _native_collapse_ascii_whitespace(raw)
    return native if native is not None else re.sub(r"\s+", " ", raw).strip()


def _read_script_identity(path: Path) -> tuple[str, str] | None:
    try:
        text = path.read_bytes().decode("utf-8-sig", errors="replace")
    except OSError:
        return None
    name = _first_xml_text(text, "ObjectName")
    if not name:
        return None
    folder = normalize_script_folder(_first_xml_text(text, "ObjectSubfolderPath"))
    return name, folder


def build_scripts_inventory(userspecific_dir: Path | None = None) -> dict[str, Any]:
    """Scan UserSpecific ``.xscr`` files into a packaging inventory."""
    roots = [userspecific_dir] if userspecific_dir is not None else fluentcontrol_userspecific_dirs()
    rows: list[dict[str, str]] = []
    by_key: dict[str, list[str]] = {}
    scanned_root = ""
    for root in roots:
        if root is None or not root.is_dir():
            continue
        scanned_root = str(root)
        for path in sorted(root.glob("*.xscr")):
            if not _GUID_RE.fullmatch(path.stem):
                continue
            identity = _read_script_identity(path)
            if identity is None:
                continue
            name, folder = identity
            key = inventory_key(folder, name)
            rows.append(
                {
                    "guid": path.stem,
                    "object_name": name,
                    "folder": folder,
                    "key": key,
                }
            )
            by_key.setdefault(key, []).append(path.stem)
        if rows:
            break
    collisions = {key: guids for key, guids in sorted(by_key.items()) if len(guids) > 1}
    return {
        "schema": "tecan.fluentcontrol.scripts_inventory.v1",
        "userspecific_dir": scanned_root,
        "script_count": len(rows),
        "name_folder_to_guids": {key: guids for key, guids in sorted(by_key.items())},
        "collisions": collisions,
        "scripts": rows,
    }


def empty_scripts_inventory(*, target_profile: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Return an explicit empty inventory without consulting the host."""
    return {
        "schema": "tecan.fluentcontrol.scripts_inventory.v1",
        "userspecific_dir": "",
        "target_profile_fingerprint": str((target_profile or {}).get("fingerprint") or ""),
        "script_count": 0,
        "name_folder_to_guids": {},
        "collisions": {},
        "scripts": [],
    }


def build_scripts_inventory_from_target_profile(profile: Mapping[str, Any]) -> dict[str, Any]:
    """Build a script inventory from selected target evidence, never the host."""
    rows: list[dict[str, str]] = []
    by_key: dict[str, list[str]] = {}
    objects = (profile.get("objects") or {}).get("userspecific") or []
    for item in objects:
        if not isinstance(item, Mapping):
            continue
        kind = _casefold_key(str(item.get("kind") or item.get("type_id") or ""))
        if kind not in {"script", "user_specific", "userspecific"} and not _casefold_key(
            str(item.get("relative_path") or "")
        ).endswith(".xscr"):
            continue
        guid = str(item.get("guid") or "").strip()
        name = str(item.get("object_name") or "").strip()
        if not guid or not name:
            continue
        folder = normalize_script_folder(item.get("object_subfolder_path") or item.get("folder"))
        key = inventory_key(folder, name)
        rows.append({"guid": guid, "object_name": name, "folder": folder, "key": key})
        by_key.setdefault(key, []).append(guid)
    rows.sort(
        key=lambda row: (
            _casefold_key(row["key"]),
            _casefold_key(row["guid"]),
        )
    )
    for values in by_key.values():
        values.sort(key=_casefold_key)
    return {
        "schema": "tecan.fluentcontrol.scripts_inventory.v1",
        "userspecific_dir": "",
        "target_profile_fingerprint": str(profile.get("fingerprint") or ""),
        "script_count": len(rows),
        "name_folder_to_guids": {key: values for key, values in sorted(by_key.items())},
        "collisions": {key: values for key, values in sorted(by_key.items()) if len(values) > 1},
        "scripts": rows,
    }


def write_scripts_inventory(path: Path, inventory: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(inventory, indent=2) + "\n", encoding="utf-8")


def load_scripts_inventory(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def find_unique_guid(
    inventory: dict[str, Any],
    object_name: str,
    folder: str,
) -> str | None:
    key = inventory_key(folder, object_name)
    mapping = inventory.get("name_folder_to_guids") or {}
    # exact key first
    guids = mapping.get(key)
    if guids is None:
        # case-insensitive fallback
        wanted = _casefold_key(key)
        for existing_key, values in mapping.items():
            if _casefold_key(str(existing_key)) == wanted:
                guids = values
                break
    if not guids:
        return None
    if len(guids) != 1:
        return None
    return str(guids[0])


def collision_preflight(
    inventory: dict[str, Any],
    object_name: str,
    folder: str,
) -> dict[str, Any]:
    key = inventory_key(folder, object_name)
    mapping = inventory.get("name_folder_to_guids") or {}
    guids: list[str] | None = mapping.get(key)
    if guids is None:
        wanted = _casefold_key(key)
        for existing_key, values in mapping.items():
            if _casefold_key(str(existing_key)) == wanted:
                guids = list(values)
                key = str(existing_key)
                break
    if not guids:
        return {
            "status": "missing",
            "key": key,
            "object_name": object_name,
            "folder": normalize_script_folder(folder),
            "guids": [],
        }
    if len(guids) > 1:
        return {
            "status": "collision",
            "key": key,
            "object_name": object_name,
            "folder": normalize_script_folder(folder),
            "guids": list(guids),
        }
    return {
        "status": "ok",
        "key": key,
        "object_name": object_name,
        "folder": normalize_script_folder(folder),
        "guids": list(guids),
        "guid": guids[0],
    }


def find_local_script_guid(
    object_name: str,
    folder: str,
    *,
    userspecific_dir: Path | None = None,
    inventory: dict[str, Any] | None = None,
) -> str | None:
    """Unique local GUID for name+folder, or None if missing/ambiguous."""
    inv = inventory if inventory is not None else build_scripts_inventory(userspecific_dir)
    return find_unique_guid(inv, object_name, folder)


def _scripts_by_object_name(inventory: dict[str, Any]) -> dict[str, list[dict[str, str]]]:
    by_name: dict[str, list[dict[str, str]]] = {}
    for row in inventory.get("scripts") or []:
        name = str(row.get("object_name") or "").strip()
        if not name:
            continue
        by_name.setdefault(_casefold_key(name), []).append(
            {
                "guid": str(row.get("guid") or ""),
                "object_name": name,
                "folder": normalize_script_folder(row.get("folder")),
            }
        )
    return by_name


def resolve_local_script_guid_for_name(
    inventory: dict[str, Any],
    object_name: str,
    *,
    preferred_folder: str = "",
) -> tuple[str | None, str]:
    """Resolve a local GUID for a script ObjectName.

    Returns ``(guid, reason)`` where reason is ``unique``, ``folder_unique``,
    ``ambiguous``, or ``missing``.
    """
    name = str(object_name or "").strip()
    if not name:
        return None, "missing"
    candidates = _scripts_by_object_name(inventory).get(_casefold_key(name)) or []
    if not candidates:
        return None, "missing"
    if len(candidates) == 1:
        return candidates[0]["guid"], "unique"
    preferred = normalize_script_folder(preferred_folder)
    if preferred:
        folder_hits = [
            row for row in candidates if _casefold_key(row["folder"]) == _casefold_key(preferred)
        ]
        if len(folder_hits) == 1:
            return folder_hits[0]["guid"], "folder_unique"
    return None, "ambiguous"


def rewrite_script_reference_guids(
    payload: bytes,
    inventory: dict[str, Any],
    *,
    type_ids: set[str] | None = None,
) -> tuple[bytes, list[dict[str, str]]]:
    """Rewrite ``<Reference>`` Script GUIDs to unique local GUIDs; skip ambiguous."""
    wanted_types = {_casefold_key(value) for value in (type_ids or {"Script"})}
    rewrites: list[dict[str, str]] = []

    def repl(match: re.Match[bytes]) -> bytes:
        old_guid = match.group(1).decode("utf-8", errors="replace").strip()
        type_id = match.group(2).decode("utf-8", errors="replace").strip()
        object_name = match.group(3).decode("utf-8", errors="replace").strip()
        if _casefold_key(type_id) not in wanted_types:
            return match.group(0)
        new_guid, reason = resolve_local_script_guid_for_name(inventory, object_name)
        if not new_guid or _casefold_key(new_guid) == _casefold_key(old_guid):
            return match.group(0)
        if reason not in {"unique", "folder_unique"}:
            return match.group(0)
        # Locate folder for audit
        folder = ""
        for row in inventory.get("scripts") or []:
            if _casefold_key(str(row.get("guid") or "")) == _casefold_key(new_guid):
                folder = normalize_script_folder(row.get("folder"))
                break
        rewrites.append(
            {
                "object_name": object_name,
                "from_guid": old_guid,
                "to_guid": new_guid,
                "folder": folder,
                "reason": reason,
            }
        )
        return (
            b"<Reference>\n      <Guid>"
            + new_guid.encode("ascii")
            + b"</Guid>\n      <TypeId>"
            + type_id.encode("utf-8")
            + b"</TypeId>\n      <ObjectName>"
            + object_name.encode("utf-8")
            + b"</ObjectName>\n    </Reference>"
        )

    rewritten = _REFERENCE_RE.sub(repl, payload)
    return rewritten, rewrites


def _index_systemspecific_objects(
    systemspecific_dir: Path,
    *,
    suffixes: set[str],
) -> dict[str, list[dict[str, str]]]:
    """Map ObjectName.casefold() -> [{guid, path, suffix}]."""
    index: dict[str, list[dict[str, str]]] = {}
    if not systemspecific_dir.is_dir():
        return index
    for path in systemspecific_dir.rglob("*"):
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        if suffix not in suffixes:
            continue
        if not _GUID_RE.fullmatch(path.stem):
            # still allow named files but prefer GUID stems
            pass
        try:
            text = path.read_bytes().decode("utf-8-sig", errors="replace")
        except OSError:
            continue
        name = _first_xml_text(text, "ObjectName") or path.stem
        index.setdefault(_casefold_key(name), []).append(
            {
                "guid": path.stem,
                "object_name": name,
                "path": str(path),
                "suffix": suffix,
            }
        )
    return index


def extract_typed_references(payload: bytes) -> list[dict[str, str]]:
    refs: list[dict[str, str]] = []
    for match in _REFERENCE_RE.finditer(payload):
        refs.append(
            {
                "guid": match.group(1).decode("utf-8", errors="replace").strip(),
                "type_id": match.group(2).decode("utf-8", errors="replace").strip(),
                "object_name": match.group(3).decode("utf-8", errors="replace").strip(),
            }
        )
    return refs


_TYPE_TO_SUFFIX = {
    "liquidclass": {".xlqc"},
    "worktableworkspace": {".xwsp"},
    "workspace": {".xwsp"},
    "worktablecomponent": {".xcmp"},
    "component": {".xcmp"},
}


def _index_systemspecific_profile_objects(
    profile: Mapping[str, Any],
) -> dict[str, list[dict[str, str]]]:
    """Index SystemSpecific objects from a selected target profile."""
    index: dict[str, list[dict[str, str]]] = {}
    for item in ((profile.get("objects") or {}).get("systemspecific") or []):
        if not isinstance(item, Mapping):
            continue
        type_id = str(item.get("type_id") or item.get("kind") or "")
        normalized = _casefold_key(type_id.replace(" ", "").replace("_", ""))
        suffixes = _TYPE_TO_SUFFIX.get(normalized, set())
        name = str(item.get("object_name") or "").strip()
        if not name or not suffixes:
            continue
        index.setdefault(_casefold_key(name), []).append(
            {
                "guid": str(item.get("guid") or ""),
                "object_name": name,
                "path": str(item.get("relative_path") or ""),
                "suffix": next(iter(suffixes)),
                "content_fingerprint": str(item.get("content_fingerprint") or ""),
            }
        )
    return index


def report_missing_system_dependencies(
    payload: bytes,
    *,
    systemspecific_dir: Path | None = None,
    base_archive_guids: set[str] | None = None,
    target_profile: Mapping[str, Any] | None = None,
    use_local_defaults: bool = True,
) -> dict[str, Any]:
    """Report dependencies from explicit target evidence or an opt-in local scan."""
    if target_profile is not None:
        root = None
        index = _index_systemspecific_profile_objects(target_profile)
        target_binding = "explicit_target_profile"
    elif use_local_defaults:
        roots = [systemspecific_dir] if systemspecific_dir is not None else fluentcontrol_systemspecific_dirs()
        root = next((path for path in roots if path is not None and path.is_dir()), None)
        index = _index_systemspecific_objects(root, suffixes={".xwsp", ".xlqc", ".xcmp"}) if root else {}
        target_binding = "local_inventory"
    else:
        root = None
        index = {}
        target_binding = "target_unbound"
    base_guids = {_casefold_key(guid) for guid in (base_archive_guids or set()) if guid}
    missing: list[dict[str, str]] = []
    present: list[dict[str, str]] = []
    review: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for ref in extract_typed_references(payload):
        type_id = ref["type_id"]
        type_key = _casefold_key(type_id.replace(" ", ""))
        wanted_suffixes = _TYPE_TO_SUFFIX.get(type_key)
        if not wanted_suffixes:
            skipped.append({**ref, "reason": "type_not_tracked"})
            continue
        guid = ref["guid"]
        name = ref["object_name"]
        if guid and _casefold_key(guid) in base_guids:
            present.append({**ref, "resolved_via": "base_zeia"})
            continue
        hits = [
            row
            for row in index.get(_casefold_key(name), [])
            if row["suffix"] in wanted_suffixes
        ]
        if any(
            _casefold_key(row["guid"]) == _casefold_key(guid)
            for row in hits
            if guid
        ):
            present.append(
                {
                    **ref,
                    "resolved_via": "target_profile_guid" if target_profile else "systemspecific_guid",
                }
            )
            continue
        if hits:
            if target_profile is not None:
                review.append({
                    **ref,
                    "status": "TARGET_PREREQ_REVIEW",
                    "reason": "target_profile_name_match_requires_identity_or_content_evidence",
                    "target_candidates": hits,
                })
            else:
                present.append(
                    {**ref, "resolved_via": "systemspecific_name", "local_guid": hits[0]["guid"]}
                )
            continue
        if target_binding == "target_unbound":
            review.append({**ref, "status": "TARGET_PREREQ_REVIEW", "reason": "target_profile_not_selected"})
        else:
            missing.append({**ref, "status": "TARGET_PREREQ", "reason": "not_in_systemspecific_or_base"})
    return {
        "schema": "tecan.fluentcontrol.target_prereq_report.v1",
        "systemspecific_dir": str(root) if root else "",
        "target_binding": target_binding,
        "target_profile_fingerprint": str((target_profile or {}).get("fingerprint") or ""),
        "target_unbound": target_binding == "target_unbound",
        "missing": missing,
        "present": present,
        "review": review,
        "skipped_untracked_types": skipped,
        "missing_count": len(missing),
        "review_count": len(review),
    }
