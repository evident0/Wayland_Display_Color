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
            "autostart": False,
            "outputs": {},
            "presets": {},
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

    def get_autostart(self) -> bool:
        return bool(self.data.get("autostart", False))

    def set_autostart(self, enabled: bool) -> None:
        self.data["autostart"] = bool(enabled)
        self.save()

    def get_output_values(self, output_key: str) -> RGBValues:
        outputs = self.data.setdefault("outputs", {})
        raw = outputs.get(output_key, {})
        return RGBValues(
            red=float(raw.get("red", 1.0)),
            green=float(raw.get("green", 1.0)),
            blue=float(raw.get("blue", 1.0)),
        ).clamp()

    def get_output_brightness(self, output_key: str) -> int:
        outputs = self.data.setdefault("outputs", {})
        raw = outputs.get(output_key, {})
        try:
            brightness = int(raw.get("brightness", 100))
        except (TypeError, ValueError):
            brightness = 100
        return max(0, min(100, brightness))

    def set_output_values(self, output_key: str, values: RGBValues) -> None:
        outputs = self.data.setdefault("outputs", {})
        values = values.clamp()
        existing = outputs.get(output_key, {})
        try:
            brightness = int(existing.get("brightness", 100))
        except (TypeError, ValueError):
            brightness = 100
        brightness = max(0, min(100, brightness))
        outputs[output_key] = {
            "red": values.red,
            "green": values.green,
            "blue": values.blue,
            "brightness": brightness,
        }
        self.save()

    def set_output_brightness(self, output_key: str, brightness: int) -> None:
        outputs = self.data.setdefault("outputs", {})
        existing = outputs.get(output_key, {})
        brightness = max(0, min(100, int(brightness)))
        outputs[output_key] = {
            "red": float(existing.get("red", 1.0)),
            "green": float(existing.get("green", 1.0)),
            "blue": float(existing.get("blue", 1.0)),
            "brightness": brightness,
        }
        self.save()

    def list_presets(self) -> list[str]:
        presets = self.data.setdefault("presets", {})
        return sorted(presets.keys())

    def save_preset(self, name: str, output_map: dict[str, RGBValues]) -> None:
        name = name.strip()
        if not name:
            return
        serialized = {
            key: {
                "red": value.red,
                "green": value.green,
                "blue": value.blue,
                "brightness": self.get_output_brightness(key),
            }
            for key, value in output_map.items()
        }
        self.data.setdefault("presets", {})[name] = {"outputs": serialized}
        self.save()

    def load_preset(self, name: str) -> dict[str, RGBValues]:
        presets = self.data.setdefault("presets", {})
        raw = presets.get(name, {}).get("outputs", {})
        result: dict[str, RGBValues] = {}
        for key, value in raw.items():
            result[key] = RGBValues(
                red=float(value.get("red", 1.0)),
                green=float(value.get("green", 1.0)),
                blue=float(value.get("blue", 1.0)),
            ).clamp()
        return result

    def load_preset_brightness(self, name: str) -> dict[str, int]:
        presets = self.data.setdefault("presets", {})
        raw = presets.get(name, {}).get("outputs", {})
        result: dict[str, int] = {}
        for key, value in raw.items():
            try:
                brightness = int(value.get("brightness", 100))
            except (TypeError, ValueError):
                brightness = 100
            result[key] = max(0, min(100, brightness))
        return result

    def delete_preset(self, name: str) -> None:
        presets = self.data.setdefault("presets", {})
        if name in presets:
            del presets[name]
            self.save()
