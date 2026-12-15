"""Gripper — moves labware between worktable slots, supports stacking."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from .expressions import Expression
from .ir.schema import (
    CgaDropFingersStep,
    CgaGetFingersStep,
    RgaTransferLabwareStep,
)
from .labware.base import Labware

if TYPE_CHECKING:
    from .worktable import Worktable


class Gripper:
    """Robotic gripper attached to a Worktable.

    `move(plate, to=(loc, pos))` performs a plain slot move.
    `move(plate, onto=other_labware)` stacks the plate on top of another
    labware that is already on the worktable (e.g. a magnet rack).
    """

    def __init__(self, worktable: Worktable) -> None:
        self._wt = worktable

    def move(
        self,
        labware: Labware | str,
        *,
        to: tuple[str, int | str | Expression] | None = None,
        onto: Labware | None = None,
        module_name: str | None = None,
        available_id: str | None = None,
        rga_route_assessment: Mapping[str, Any] | None = None,
        rga_topology_transition: Mapping[str, Any] | None = None,
        rga_logical_occupancy: Mapping[str, Any] | None = None,
        rga_physical_limitations: list[Mapping[str, Any]] | None = None,
    ) -> None:
        if (to is None) == (onto is None):
            raise TypeError("Gripper.move requires exactly one of `to=` or `onto=`")

        if onto is not None:
            if onto.slot is None:
                raise ValueError(
                    f"Cannot stack onto {onto.label!r}: it is not placed on the worktable"
                )
            dest_loc, dest_pos = onto.slot
        else:
            dest_loc, dest_pos = to  # type: ignore[misc]

        labware_name = labware.label if isinstance(labware, Labware) else labware
        rga_module = (
            (module_name if module_name is not None else None)
            or getattr(self._wt, "rga_module_name", None)
            or ""
        )
        rga_available = (
            available_id
            if available_id is not None
            else getattr(self._wt, "available_id", None)
        )
        self._wt._emit(CgaGetFingersStep(labware_name=labware_name))
        self._wt._emit(RgaTransferLabwareStep(
            labware_name=labware_name,
            destination_location=dest_loc,
            destination_site=dest_pos,
            module_name=str(rga_module or ""),
            available_id=rga_available,
            rga_route_assessment=dict(rga_route_assessment) if rga_route_assessment is not None else None,
            rga_topology_transition=(
                dict(rga_topology_transition) if rga_topology_transition is not None else None
            ),
            rga_logical_occupancy=dict(rga_logical_occupancy) if rga_logical_occupancy is not None else None,
            rga_physical_limitations=[dict(item) for item in (rga_physical_limitations or [])],
        ))
        self._wt._emit(CgaDropFingersStep(labware_name=labware_name))

    def get_fingers(
        self,
        *,
        labware_name: str | None = None,
        device_alias: str | None = None,
        available_id: str | None = None,
    ) -> None:
        """Emit a standalone CGA get-fingers command without an RGA move."""
        self._wt._emit(CgaGetFingersStep(
            labware_name=labware_name,
            device_alias=device_alias,
            available_id=available_id,
        ))

    def drop_fingers(
        self,
        *,
        labware_name: str | None = None,
        device_alias: str | None = None,
        available_id: str | None = None,
        use_source_as_back_position: str = "BackToPosition",
    ) -> None:
        """Emit a standalone CGA drop-fingers command without an RGA move."""
        self._wt._emit(CgaDropFingersStep(
            labware_name=labware_name,
            device_alias=device_alias,
            available_id=available_id,
            use_source_as_back_position=use_source_as_back_position,
        ))
