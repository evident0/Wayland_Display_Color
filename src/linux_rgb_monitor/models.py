from dataclasses import dataclass


@dataclass
class RGBValues:
    red: float = 1.0
    green: float = 1.0
    blue: float = 1.0
    saturation: float = 1.0
    contrast: float = 1.0
    gamma: float = 1.0

    def clamp(self) -> "RGBValues":
        self.red = max(0.0, min(1.0, float(self.red)))
        self.green = max(0.0, min(1.0, float(self.green)))
        self.blue = max(0.0, min(1.0, float(self.blue)))
        self.saturation = max(0.0, min(2.0, float(self.saturation)))
        self.contrast = max(0.5, min(2.0, float(self.contrast)))
        self.gamma = max(0.5, min(2.5, float(self.gamma)))
        return self


@dataclass
class OutputInfo:
    wl_name: int
    name: str
    description: str
    make: str
    model: str
    version: int
    gamma_size: int = 0
    supported: bool = False
    conflict: str = ""
    backend: str = "none"
    output_id: int | None = None
