from __future__ import annotations

import json
import sys
from dataclasses import asdict
from pathlib import Path

from .models import LIMITS, RGBValues


class ConfigStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or Path.home() / ".config" / "linux-rgb-monitor" / "config.json"
        self.data: dict = {"enabled": True, "outputs": {}}
        self._load()

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:
            print(f"linux-rgb-monitor: ignoring unreadable config {self.path}: {exc}", file=sys.stderr)
            return
        if isinstance(raw, dict):
            self.data.update(raw)
        if not isinstance(self.data["outputs"], dict):
            self.data["outputs"] = {}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.path.with_suffix(".tmp")
        temp_path.write_text(json.dumps(self.data, indent=2, sort_keys=True), encoding="utf-8")
        temp_path.replace(self.path)

    def get_enabled(self) -> bool:
        return bool(self.data["enabled"])

    def set_enabled(self, enabled: bool) -> None:
        self.data["enabled"] = bool(enabled)
        self.save()

    def get_output_values(self, output_name: str) -> RGBValues:
        raw = self.data["outputs"].get(output_name)
        if not isinstance(raw, dict):
            return RGBValues()
        return RGBValues(**{key: raw[key] for key in LIMITS if isinstance(raw.get(key), (int, float))})

    def set_output_values(self, output_name: str, values: RGBValues) -> None:
        self.data["outputs"][output_name] = asdict(values)
        self.save()
