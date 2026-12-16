"""Shared helpers for Tecan XML readers."""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from tecan_common import xml_compat as ET
from tecan_common.native_acceleration import (
    ascii_casefold_trim_required as _native_ascii_casefold_trim,
)
from tecan_common.native_acceleration import (
    ascii_lower_required as _native_ascii_lower,
)
from tecan_common.native_acceleration import (
    ascii_variable_name_is_valid as _native_ascii_variable_name_is_valid,
)
from tecan_common.native_acceleration import (
    canonical_json_required as _native_canonical_json,
)
from tecan_common.native_acceleration import (
    command_short_name_required as _native_command_short_name,
)
from tecan_common.native_acceleration import (
    compact_list_required as _native_compact_list,
)
from tecan_common.native_acceleration import (
    decode_text_bytes_required as _native_decode_text_bytes,
)
from tecan_common.native_acceleration import (
    extension_counts_required as _native_extension_counts,
)
from tecan_common.native_acceleration import (
    path_suffixes_required as _native_path_suffixes,
)
from tecan_common.native_acceleration import (
    read_text_file_required as _native_read_text_file,
)
from tecan_common.native_acceleration import (
    to_jsonable_containers_required as _native_to_jsonable_containers,
)

from .command_registry import registry_command_family

_SQL_IDENTIFIER_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")

TECAN_EXTENSIONS = {
    ".zeia",
    ".xscr",
    ".xcmp",
    ".xwsp",
    ".xlqc",
    ".xlcp",
    ".xsit",
    ".gwl",
    ".twl",
    ".xml",
}


def read_text(path: str | Path) -> str:
    p = Path(path)
    native = _native_read_text_file(p)
    if native is not None:
        return native
    data = p.read_bytes()
    native = _native_decode_text_bytes(data)
    if native is not None:
        return native
    for encoding in ("utf-8-sig", "utf-8", "utf-16"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", errors="replace")


def parse_xml_text(
    text: str,
    *,
    max_bytes: int = ET.MAX_XML_BYTES,
    max_depth: int = ET.MAX_XML_DEPTH,
    use_native: bool = True,
) -> ET.Element:
    return ET.fromstring(
        text, max_bytes=max_bytes, max_depth=max_depth, use_native=use_native
    )


def _lower_suffix(suffix: str) -> str:
    native = _native_ascii_lower(suffix)
    return native if native is not None else suffix.lower()


def extension_counts_from_suffixes(suffixes: Iterable[str]) -> dict[str, int]:
    normalized_suffixes = [suffix or "<none>" for suffix in suffixes]
    native = _native_extension_counts(normalized_suffixes)
    if native is not None:
        return native
    return dict(sorted(Counter(normalized_suffixes).items()))


def extension_counts(names: Iterable[str | Path]) -> dict[str, int]:
    if type(names) in (list, tuple):
        suffixes = _native_path_suffixes(names)
        if suffixes is None:
            suffixes = [
                _lower_suffix(Path(name).suffix) or "<none>" for name in names
            ]
        return extension_counts_from_suffixes(suffixes)
    counts: Counter[str] = Counter()
    for name in names:
        suffix = _lower_suffix(Path(name).suffix) or "<none>"
        counts[suffix] += 1
    return dict(sorted(counts.items()))


def _sql_identifier_is_valid(value: Any) -> bool:
    """Match the existing SQL identifier regex, accelerating ordinary ASCII names."""
    if type(value) is str and value.endswith("\n"):
        # Python's ``$`` also matches immediately before one final newline.
        return _SQL_IDENTIFIER_RE.match(value) is not None
    native = _native_ascii_variable_name_is_valid(value)
    if native is not None:
        return native
    return _SQL_IDENTIFIER_RE.match(value) is not None


def command_short_name(type_name: str) -> str:
    native = _native_command_short_name(type_name)
    if native is not None:
        return native
    short = type_name.split(".")[-1]
    short = re.sub(r"DataV\d+$", "", short)
    short = re.sub(r"CommandDataV\d+$", "Command", short)
    short = re.sub(r"ScriptCommandDataV\d+$", "Command", short)
    return short


def command_family(type_name: str) -> str:
    registry_family = registry_command_family(type_name)
    if registry_family:
        return registry_family
    if type(type_name) is str and type_name.strip() == type_name:
        native = _native_ascii_casefold_trim(type_name)
        t = native if native is not None else type_name.lower()
    else:
        t = type_name.lower()
    if "touchtools" in t or ".rup." in t:
        return "TouchTools/RUP"
    if "liha" in t or "fca" in t:
        return "LiHa/FCA"
    if "mca384" in t:
        return "MCA384"
    if "mca96" in t or ".mca." in t:
        return "MCA96"
    if "rga" in t or "cga" in t or "gripper" in t:
        return "RGA/CGA"
    if "worklist" in t:
        return "Worklist"
    if "worktable" in t or "addlabware" in t or "removelabware" in t:
        return "Worktable"
    if "variable" in t:
        return "Variables"
    if (
        "loopgroup" in t
        or "conditionalgroup" in t
        or "alternategroup" in t
        or "scriptgroup" in t
    ):
        return "Control flow"
    if (
        "commentstatement" in t
        or "userprompt" in t
        or "delay" in t
        or "waitstatement" in t
        or "timer" in t
        or "leavestatement" in t
    ):
        return "User/script flow"
    if "subroutine" in t:
        return "Subroutine"
    if "applicationdriver" in t or "executeapplication" in t or "executevbscript" in t:
        return "External application"
    if "smartcommands" in t:
        return "Smart command"
    if t.startswith("system."):
        return "Internal value"
    return "Other"


def compact_list(values: Iterable[str], *, limit: int = 20) -> list[str]:
    native = _native_compact_list(values, limit)
    if native is not None:
        return native
    out: list[str] = []
    for value in values:
        if value and value not in out:
            out.append(value)
        if len(out) >= limit:
            break
    return out


def fast_json_dumps(value: Any) -> str:
    """Use Rust for canonical JSON when available, with the original fallback."""
    encoded = _native_canonical_json(value)
    if encoded is not None:
        return encoded
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def to_jsonable(value: Any) -> Any:
    native = _native_to_jsonable_containers(value)
    if native is not None:
        return native[1]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Counter):
        return dict(value)
    if isinstance(value, set):
        return sorted(value)
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, list):
        return [to_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {str(key): to_jsonable(item) for key, item in value.items()}
    return value


def _connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _connection_arg(
    value: str | Path | sqlite3.Connection,
) -> tuple[sqlite3.Connection, bool, str]:
    if isinstance(value, sqlite3.Connection):
        value.row_factory = sqlite3.Row
        return value, False, ""
    path = Path(value)
    return _connect(path), True, str(path)
