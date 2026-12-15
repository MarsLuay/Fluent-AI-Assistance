"""MCA-96 pipetting head.

Authoring-side methods on this object emit one IR step per call. The
Simulator consumes the IR list and reconstructs head state (adapter, tip
contents) from scratch — head methods themselves don't mutate twin state.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..expressions import Expression
from ..ir.schema import (
    AspirateStep,
    DispenseStep,
    DropHeadAdapterStep,
    GetHeadAdapterStep,
    Mca384EmptyTipsStep,
    Mca384MixStep,
    PickUpTipsStep,
    SetTipsBackStep,
)
from ..labware.adapters import EvaAdapter
from ..labware.base import Labware

if TYPE_CHECKING:
    from ..worktable import Worktable


@dataclass
class Tip:
    """One pipetting tip on the head. `layers` is FIFO when dispensing."""

    capacity_ul: float
    layers: list = field(default_factory=list)  # list[Layer]

    @property
    def volume_ul(self) -> float:
        return sum(layer.volume_ul for layer in self.layers)

    @property
    def is_empty(self) -> bool:
        return not self.layers


_DEFAULT_MCA_ADAPTER = "EVA[001]"


class MCA96Head:
    """The MCA-96 pipetting head. Bound to a Worktable on construction."""

    def __init__(self, worktable: Worktable) -> None:
        self._wt = worktable

    # ── Adapter ─────────────────────────────────────────────────────

    def mount_adapter(self, adapter: EvaAdapter | None = None) -> None:
        """Mount a head adapter.

        With no argument, references the default EVA catalog name directly —
        EVA does not need to be placed on the worktable; the FluentControl
        renderer treats it as a head accessory. Pass an explicit `EvaAdapter`
        instance to override the catalog name.
        """
        labware_name = adapter.catalog_name if adapter is not None else _DEFAULT_MCA_ADAPTER
        self._wt._emit(GetHeadAdapterStep(labware_name=labware_name))

    def drop_adapter(self, adapter: EvaAdapter | None = None) -> None:
        labware_name = adapter.catalog_name if adapter is not None else _DEFAULT_MCA_ADAPTER
        self._wt._emit(DropHeadAdapterStep(labware_name=labware_name))

    # ── Tips ────────────────────────────────────────────────────────

    def _label(self, labware: Labware | str) -> str:
        return labware.label if isinstance(labware, Labware) else labware

    def pick_up(
        self,
        tip_box: Labware | str,
        *,
        tip_columns: list[int] | None = None,
        tip_count: int | None = None,
        partial_columns: int | None = None,
        partial_rows: int | None = None,
        partial_column_offset: float | str | Expression = 0,
        partial_rows_offset: float | str | Expression = 0,
        well_offset: float | str | Expression = 0,
        position_first_tip_x: float | str | Expression = 0,
        position_first_tip_y: float | str | Expression = 0,
        compartment: int = 1,
        first_tip_x_position: float | str | Expression = 1,
        first_tip_y_position: float | str | Expression = 1,
        last_tip_x_position: float | str | Expression | None = None,
        last_tip_y_position: float | str | Expression | None = None,
        column: float | str | Expression = 0,
        row: float | str | Expression = 0,
        row_offset: float | str | Expression = 0,
        column_offset: float | str | Expression = 0,
        orientation_phi: float | str | Expression = 0,
        orientation_psi: float | str | Expression = 0,
        orientation_theta: float | str | Expression = 0,
        remove_rack: bool = False,
        subsequent_pipetting_direction_is_row: bool = False,
        blowout_airgap: int = 0,
        head_position: str = "Left",
    ) -> None:
        kwargs: dict = {
            "labware_name": self._label(tip_box),
            "partial_column_offset": partial_column_offset,
            "partial_rows_offset": partial_rows_offset,
            "well_offset": well_offset,
            "position_first_tip_x": position_first_tip_x,
            "position_first_tip_y": position_first_tip_y,
            "compartment": compartment,
            "first_tip_x_position": first_tip_x_position,
            "first_tip_y_position": first_tip_y_position,
            "last_tip_x_position": last_tip_x_position,
            "last_tip_y_position": last_tip_y_position,
            "column": column,
            "row": row,
            "row_offset": row_offset,
            "column_offset": column_offset,
            "orientation_phi": orientation_phi,
            "orientation_psi": orientation_psi,
            "orientation_theta": orientation_theta,
            "remove_rack": remove_rack,
            "subsequent_pipetting_direction_is_row": subsequent_pipetting_direction_is_row,
            "blowout_airgap": blowout_airgap,
            "head_position": head_position,
        }
        if tip_columns is not None:
            kwargs["tip_columns"] = tip_columns
        if tip_count is not None:
            kwargs["tip_count"] = tip_count
        if partial_columns is not None:
            kwargs["partial_columns"] = partial_columns
        if partial_rows is not None:
            kwargs["partial_rows"] = partial_rows
        if last_tip_x_position is None:
            kwargs.pop("last_tip_x_position")
        if last_tip_y_position is None:
            kwargs.pop("last_tip_y_position")
        self._wt._emit(PickUpTipsStep(**kwargs))

    def return_tips(self, tip_box: Labware | str | None = None) -> None:
        labware_name = self._label(tip_box) if tip_box is not None else None
        self._wt._emit(SetTipsBackStep(labware_name=labware_name))

    # ── Pipetting ───────────────────────────────────────────────────

    def aspirate(
        self,
        target: Labware | str,
        volume_ul: float | str | Expression,
        *,
        liquid_class: str,
    ) -> None:
        """Aspirate from `target` (auto-parallel over the labware's wells).

        `liquid_class` is required and must be the exact FluentControl
        liquid-class name. No defaults are pulled from elsewhere.
        """
        self._wt._emit(AspirateStep(
            labware_name=self._label(target),
            volume=volume_ul,
            liquid_class=liquid_class,
        ))

    def dispense(
        self,
        target: Labware | str,
        volume_ul: float | str | Expression,
        *,
        liquid_class: str,
    ) -> None:
        self._wt._emit(DispenseStep(
            labware_name=self._label(target),
            volume=volume_ul,
            liquid_class=liquid_class,
        ))

    def mix(
        self,
        target: Labware | str,
        volume_ul: float | str | Expression,
        *,
        cycles: int | str | Expression = 10,
        liquid_class: str,
    ) -> None:
        self._wt._emit(Mca384MixStep(
            labware_name=self._label(target),
            volume=volume_ul,
            cycles=cycles,
            liquid_class=liquid_class,
        ))

    def empty_tips(
        self,
        target: Labware | str,
        volume_ul: float | str | Expression,
        *,
        liquid_class: str | None = None,
    ) -> None:
        self._wt._emit(Mca384EmptyTipsStep(
            labware_name=self._label(target),
            volume=volume_ul,
            liquid_class=liquid_class,
        ))
