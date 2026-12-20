from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass
class SimulationOptions:
    fail_on_opaque: bool = False
    min_coverage: float | None = None
    strict: bool = False
    subroutine_registry: Any = None
    record_snapshots: bool | str = True
    snapshot_mode: str | None = None
    # Test-only/offline injected outcomes keyed by macro name. Values may be a
    # single outcome or a list consumed once per invocation.
    driver_outcomes: Mapping[str, Any] | None = None
