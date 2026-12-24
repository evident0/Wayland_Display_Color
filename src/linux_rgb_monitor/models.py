from __future__ import annotations

import math
from dataclasses import dataclass, fields

LIMITS = {
    "red": (0.0, 1.0),
    "green": (0.0, 1.0),
    "blue": (0.0, 1.0),
    "contrast": (0.5, 2.0),
    "gamma": (0.5, 2.5),
    "saturation": (0.0, 2.0),
}


@dataclass(frozen=True)
class RGBValues:
    """Adjustment factors, always within LIMITS; 1.0 means unchanged."""

    red: float = 1.0
    green: float = 1.0
    blue: float = 1.0
    contrast: float = 1.0
    gamma: float = 1.0
    saturation: float = 1.0

    def __post_init__(self) -> None:
        for field in fields(self):
            minimum, maximum = LIMITS[field.name]
            value = float(getattr(self, field.name))
            value = max(minimum, min(maximum, value)) if math.isfinite(value) else 1.0
            object.__setattr__(self, field.name, value)


@dataclass
class OutputInfo:
    name: str
    description: str = ""
    make: str = ""
    model: str = ""
    gamma_size: int = 0
    backend: str = "none"
    conflict: str = ""

    @property
    def supported(self) -> bool:
        return self.backend != "none" and not self.conflict
