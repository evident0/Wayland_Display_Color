from __future__ import annotations

import json
from pathlib import Path

from .models import RGBValues


class ConfigStore:
    def __init__(self, path: Path | None = None) -> None:
        if path is None:
            path = Path.home() / ".config" / "linux-rgb-monitor" / "config.json"
        self.path = path
        self.data = {
            "enabled": True,
            "outputs": {},
        }
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self.data.update(raw)
        except (OSError, json.JSONDecodeError):
            pass

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.path.with_suffix(".tmp")
        temp_path.write_text(json.dumps(self.data, indent=2, sort_keys=True), encoding="utf-8")
        temp_path.replace(self.path)

    def get_enabled(self) -> bool:
        return bool(self.data.get("enabled", True))

    def set_enabled(self, enabled: bool) -> None:
        self.data["enabled"] = bool(enabled)
        self.save()

    def get_output_values(self, output_key: str) -> RGBValues:
        outputs = self.data.setdefault("outputs", {})
        raw = outputs.get(output_key, {})
        return RGBValues(
            red=float(raw.get("red", 1.0)),
            green=float(raw.get("green", 1.0)),
            blue=float(raw.get("blue", 1.0)),
            saturation=float(raw.get("saturation", 1.0)),
            contrast=float(raw.get("contrast", 1.0)),
            gamma=float(raw.get("gamma", 1.0)),
        ).clamp()

    def set_output_values(self, output_key: str, values: RGBValues) -> None:
        outputs = self.data.setdefault("outputs", {})
        values = values.clamp()
        outputs[output_key] = {
            "red": values.red,
            "green": values.green,
            "blue": values.blue,
            "saturation": values.saturation,
            "contrast": values.contrast,
            "gamma": values.gamma,
        }
        self.save()
