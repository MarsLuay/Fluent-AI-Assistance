"""LiHa authoring helpers."""

from __future__ import annotations

from collections.abc import Sequence

from ..expressions import Expression
from ..ir.schema import (
    LihaAspirateStep,
    LihaDispenseStep,
    LihaDropTipsStep,
    LihaEmptyTipsStep,
    LihaGetTipsStep,
    LihaMixStep,
)
from ..labware.base import Labware

LihaVolume = float | int | str | Expression


class LiHa:
    """Liquid Handling Arm authoring facade."""

    def __init__(self, worktable) -> None:
        self.worktable = worktable

    @staticmethod
    def _label(labware: Labware | str | None) -> str | None:
        if labware is None:
            return None
        if isinstance(labware, str):
            return labware
        return labware.label

    def get_tips(
        self,
        labware: Labware | str | None = None,
        *,
        tip_channels: Sequence[int] | None = None,
        tip_index: int | None = None,
    ) -> None:
        self.worktable._emit(
            LihaGetTipsStep(
                labware_name=self._label(labware),
                tip_channels=list(tip_channels) if tip_channels is not None else None,
                tip_index=tip_index if tip_channels is None else None,
            )
        )

    def drop_tips(
        self,
        labware: Labware | str | None = None,
        *,
        tip_channels: Sequence[int] | None = None,
        skip_if_nothing_mounted: bool = False,
        tip_mask: str | None = None,
        tip_offset: int | None = None,
        tip_spacing: float | None = None,
        device_alias: str | None = None,
        available_id: str | None = None,
    ) -> None:
        self.worktable._emit(
            LihaDropTipsStep(
                labware_name=self._label(labware),
                tip_channels=list(tip_channels) if tip_channels is not None else None,
                skip_if_nothing_mounted=skip_if_nothing_mounted,
                tip_mask=tip_mask,
                tip_offset=tip_offset,
                tip_spacing=tip_spacing,
                device_alias=device_alias,
                available_id=available_id,
            )
        )

    def aspirate(
        self,
        labware: Labware | str,
        volume: LihaVolume | Sequence[LihaVolume],
        *,
        liquid_class: str | None = None,
        well_offset: int | str | Expression | None = None,
    ) -> None:
        volume_scalar, volumes = self._volume_args(volume)
        self.worktable._emit(
            LihaAspirateStep(
                labware_name=self._label(labware) or "",
                volume=volume_scalar,
                liquid_class=liquid_class,
                well_offset=well_offset,
                volumes=volumes,
            )
        )

    def dispense(
        self,
        labware: Labware | str,
        volume: LihaVolume | Sequence[LihaVolume],
        *,
        liquid_class: str | None = None,
        well_offset: int | str | Expression | None = None,
    ) -> None:
        volume_scalar, volumes = self._volume_args(volume)
        self.worktable._emit(
            LihaDispenseStep(
                labware_name=self._label(labware) or "",
                volume=volume_scalar,
                liquid_class=liquid_class,
                well_offset=well_offset,
                volumes=volumes,
            )
        )

    def mix(
        self,
        labware: Labware | str,
        volume: LihaVolume | Sequence[LihaVolume],
        *,
        cycles: int | str | Expression = 10,
        liquid_class: str | None = None,
        well_offset: int | str | Expression | None = None,
    ) -> None:
        volume_scalar, volumes = self._volume_args(volume)
        self.worktable._emit(
            LihaMixStep(
                labware_name=self._label(labware) or "",
                volume=volume_scalar,
                cycles=cycles,
                liquid_class=liquid_class,
                well_offset=well_offset,
                volumes=volumes,
            )
        )

    def empty_tips(
        self,
        labware: Labware | str,
        volume: LihaVolume = 0,
        *,
        liquid_class: str | None = None,
    ) -> None:
        self.worktable._emit(
            LihaEmptyTipsStep(
                labware_name=self._label(labware) or "",
                volume=volume,
                liquid_class=liquid_class,
            )
        )

    @staticmethod
    def _volume_args(volume: LihaVolume | Sequence[LihaVolume]) -> tuple[LihaVolume, list[LihaVolume] | None]:
        if isinstance(volume, (str, bytes)) or not isinstance(volume, Sequence):
            return volume, None
        volumes = list(volume)
        if not volumes:
            return 0, None
        return volumes[0], volumes
