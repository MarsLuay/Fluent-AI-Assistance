"""Generic readers for catalog-like XML objects."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from tecan_common.native_acceleration import (
    ascii_case_insensitive_substring_match_values as _native_custom_marker_match,
)
from tecan_common.native_acceleration import (
    pin_reference_candidates as _native_pin_reference_candidates,
)
from tecan_common.native_acceleration import (
    xml_asset_reference_names as _native_xml_asset_reference_names,
)
from tecan_common.native_acceleration import (
    xml_kind_from_suffix as _native_xml_kind_from_suffix,
)
from tecan_common.xml_helpers import grouped_texts_excluding, texts_by_name

from .common import parse_xml_text, read_text


def inspect_xml_object(
    path: str | Path, *, source_name: str | None = None
) -> dict[str, Any]:
    text = read_text(path)
    return inspect_xml_object_text(
        text,
        source_name=source_name or str(path),
        suffix=Path(source_name or path).suffix,
    )


def inspect_xml_object_text(
    text: str, *, source_name: str, suffix: str = ""
) -> dict[str, Any]:
    root = parse_xml_text(text)
    grouped = texts_by_name(
        root,
        {
            "ObjectName",
            "TypeId",
            "FunctionalGroup",
            "FootPrint",
            "Renderer",
            "Guid",
            "GUID",
            "Description",
            "BaseWorktableName",
            "BaseWorktableGuid",
            "LiquidClassName",
            "Name",
            "ComponentGuid",
            "SiteGuid",
        },
    )
    def first_grouped(name: str) -> str:
        values = grouped.get(name, [])
        return values[0] if values else ""

    object_name = first_grouped("ObjectName") or first_grouped("Name")
    pin_refs = _pin_refs(text)
    asset_refs = _asset_refs(text)
    kind = _kind_from_suffix(suffix)
    return {
        "kind": kind,
        "source": source_name,
        "entry": source_name,
        "object_name": object_name,
        "type_id": first_grouped("TypeId"),
        "functional_group": first_grouped("FunctionalGroup"),
        "footprint": first_grouped("FootPrint"),
        "renderer": first_grouped("Renderer"),
        "description": first_grouped("Description"),
        "component_guid": first_grouped("ComponentGuid"),
        "site_guid": first_grouped("SiteGuid"),
        "base_worktable_name": first_grouped("BaseWorktableName"),
        "base_worktable_guid": first_grouped("BaseWorktableGuid"),
        "names": grouped.get("Name", [])[:50],
        "guids": [*grouped.get("Guid", []), *grouped.get("GUID", [])][:20],
        "workspace_guid": Path(str(source_name).replace("\\", "/")).stem
        if kind == "workspace"
        else "",
        "pin_refs": pin_refs,
        "asset_refs": asset_refs,
        "custom_part": bool(
            pin_refs or asset_refs or _has_custom_marker(object_name)
        ),
        "source_metadata": {"unknown_fields": _unknown_fields(root)},
    }


def _has_custom_marker(value: str) -> bool:
    native = _native_custom_marker_match([value], "custom")
    if native is not None:
        return native[0]
    return "custom" in value.casefold()


def _unknown_fields(root: Any) -> dict[str, list[str]]:
    known = {
        "ObjectName", "TypeId", "FunctionalGroup", "FootPrint", "Renderer",
        "Guid", "GUID", "Description", "BaseWorktableName", "BaseWorktableGuid",
        "LiquidClassName", "Name", "ComponentGuid", "SiteGuid",
    }
    return grouped_texts_excluding(root, known, limit=20)


def _kind_from_suffix(suffix: str) -> str:
    native = _native_xml_kind_from_suffix(suffix)
    if native is not None:
        return native
    suffix = suffix.lower()
    return {
        ".xcmp": "component",
        ".xwsp": "workspace",
        ".xlqc": "liquid_class",
        ".xlcp": "liquid_class_map",
        ".xsit": "site",
        ".xcon": "connector",
        ".xml": "xml",
    }.get(suffix, suffix.lstrip(".") or "xml")


def _pin_refs(text: str) -> list[str]:
    native = _native_pin_reference_candidates([text])
    if native is not None:
        return native
    refs = set(
        re.findall(
            r"\b(?:GIO\d+_Pin\d+|Worktable_[A-Za-z0-9_]*Pin[A-Za-z0-9_]*|WorktablePin_[A-Za-z0-9_]+)\b",
            text,
        )
    )
    return sorted(refs)


def _asset_refs(text: str) -> list[str]:
    native = _native_xml_asset_reference_names(text)
    if native is not None:
        return native
    refs = set()
    for match in re.findall(
        r"[^<>\"]+\.(?:bmp|gif|jpe?g|png|tiff?)", text, flags=re.IGNORECASE
    ):
        value = match.strip()
        if value:
            refs.add(Path(value.replace("\\", "/")).name)
    return sorted(refs)
