"""Simulator — walks the protocol IR and reconstructs a snapshotted twin."""

from .invariants import (
    CannotAspirateError,
    InsufficientVolumeError,
    InvalidSlotError,
    MissingAdapterError,
    MissingSimValueError,
    MissingTipsError,
    OccupiedSlotError,
    OverdrawError,
    SimulationError,
)
from .report import EffectKind, SimulationFailure, SimulationReport, StepCoverage
from .snapshots import Snapshot
from .subroutine_lifecycle import (
    LifecycleFinding,
    SubroutineLifecycleReport,
    analyze_subroutine_lifecycle,
)
from .walk import Simulator

__all__ = [
    "CannotAspirateError",
    "EffectKind",
    "InsufficientVolumeError",
    "InvalidSlotError",
    "LifecycleFinding",
    "MissingAdapterError",
    "MissingSimValueError",
    "MissingTipsError",
    "OccupiedSlotError",
    "OverdrawError",
    "SimulationError",
    "SimulationFailure",
    "SimulationReport",
    "Simulator",
    "Snapshot",
    "StepCoverage",
    "SubroutineLifecycleReport",
    "analyze_subroutine_lifecycle",
]
