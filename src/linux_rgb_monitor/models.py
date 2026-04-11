from dataclasses import dataclass


@dataclass
class RGBValues:
    red: float = 1.0
    green: float = 1.0
    blue: float = 1.0

    def clamp(self) -> "RGBValues":
        self.red = max(0.0, min(1.0, float(self.red)))
        self.green = max(0.0, min(1.0, float(self.green)))
        self.blue = max(0.0, min(1.0, float(self.blue)))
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
