"""Labware classes — first-class objects placeable on a Worktable.

v1.1 hierarchy (10 behavioral families):

- `Plate` (with `Plate96`/`Plate96Deep`/`Plate384`)
- `Trough` (with `Trough25mL`/`Trough100mL`/`Waste`)
- `TipBox` (with `MCA*Box`/`FCA*Box`)
- `MagnetRack`
- `TubeRack`
- `WashStation`, `WasteChute`, `Hotel`, `FixedDeck` — deck items
- `Adapter` (with `EvaAdapter`)
"""

from .adapters import Adapter, EvaAdapter
from .base import (
    CatalogIndexMissing,
    ExternalLabware,
    Labware,
    Layer,
    Well,
)
from .deckitems import FixedDeck, Hotel, WashStation, WasteChute
from .magnet import MagnetRack
from .plates import Plate, Plate96, Plate96Deep, Plate384
from .tipboxes import (
    FCA50Box,
    FCA200Box,
    FCA1000Box,
    MCA100Box,
    MCA200Box,
    MCA500Box,
    TipBox,
    TipLocation,
)
from .troughs import Trough, Trough25mL, Trough100mL, Waste
from .tuberack import TubeRack

__all__ = [
    "Adapter",
    "CatalogIndexMissing",
    "EvaAdapter",
    "ExternalLabware",
    "FCA50Box",
    "FCA200Box",
    "FCA1000Box",
    "FixedDeck",
    "Hotel",
    "Labware",
    "Layer",
    "MCA100Box",
    "MCA200Box",
    "MCA500Box",
    "MagnetRack",
    "Plate",
    "Plate96",
    "Plate96Deep",
    "Plate384",
    "TipBox",
    "TipLocation",
    "Trough",
    "Trough25mL",
    "Trough100mL",
    "TubeRack",
    "WashStation",
    "Waste",
    "WasteChute",
    "Well",
]


# Map category strings (from catalog inference) to their default Python class.
# Used by Worktable.from_workspace() for dispatching auto-placed labware.
CATEGORY_TO_CLASS: dict[str, type[Labware]] = {
    "plate": Plate,
    "trough": Trough,
    "tip_box": TipBox,
    "magnet_rack": MagnetRack,
    "tube_rack": TubeRack,
    "wash_station": WashStation,
    "waste_chute": WasteChute,
    "hotel": Hotel,
    "adapter": Adapter,
    "fixed_deck": FixedDeck,
}
