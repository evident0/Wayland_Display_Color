"""KDE backend: applies adjustments as an ICC profile through kscreen-doctor."""
from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path

from .color import is_neutral
from .icc_profile import build_icc_profile
from .models import RGBValues

TIMEOUT_SECONDS = 8
# KWin reads the MHC2 matrix (needed for saturation) since Plasma 6.6.
KWIN_MHC2_MIN_VERSION = (6, 6)
PROFILE_SOURCES = ("sRGB", "ICC", "EDID")
ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*m")


@dataclass
class ColorState:
    icc_capable: bool
    path: str
    source: str | None  # None when kscreen-doctor predates colorProfileSource
    hdr: bool
    wcg: bool


def _run(command: list[str]) -> str:
    """Run a KDE command, turning every failure into a readable RuntimeError."""
    try:
        return subprocess.run(command, check=True, capture_output=True, text=True, timeout=TIMEOUT_SECONDS).stdout
    except FileNotFoundError as exc:
        raise RuntimeError(f"{command[0]} is not installed") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{command[0]} timed out") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or "").strip() or f"exit code {exc.returncode}"
        raise RuntimeError(f"{command[0]} failed: {detail}") from exc


def parse_profile_source(text: str, output_name: str) -> str | None:
    """Read the profile source from "kscreen-doctor -o"; the JSON output lacks it."""
    in_output = False
    for line in ANSI_ESCAPE.sub("", text).splitlines():
        line = line.strip()
        if line.startswith("Output:"):
            fields = line.split()
            in_output = len(fields) > 2 and fields[2] == output_name
        elif in_output and line.startswith("Color profile source:"):
            value = line.split(":", 1)[1].strip()
            return value if value in PROFILE_SOURCES else None
    return None


def _safe_name(output_name: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in output_name)


class KScreenBackend:
    def __init__(self) -> None:
        self.supports_saturation = False
        self._applied_paths: dict[str, str] = {}

    def load_outputs(self) -> set[str]:
        """Return the output names KScreen knows about, or raise RuntimeError."""
        self.supports_saturation = self._kwin_version() >= KWIN_MHC2_MIN_VERSION
        return {output["name"] for output in self._outputs() if isinstance(output.get("name"), str)}

    def apply(self, name: str, values: RGBValues) -> None:
        if not self.supports_saturation:
            values = replace(values, saturation=1.0)
        if is_neutral(values):
            self.clear(name)
            return

        current = self._query(name)
        if not current.icc_capable:
            raise RuntimeError("KWin reports that this output does not support ICC profiles")
        if current.hdr or current.wcg:
            mode = "HDR" if current.hdr else "Wide color gamut"
            raise RuntimeError(f"{mode} is on, so KWin ignores the color profile. Turn it off in Display settings.")

        path = self.profile_path(name, values)
        active = self._is_own_active(current)
        if active and current.path == str(path) and path.is_file():
            self._applied_paths[name] = str(path)
            return
        if not active:
            self._save_previous(name, current)

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(build_icc_profile(values))
        self._set(name, str(path), "ICC" if current.source is not None else None)
        self._remember(name, str(path))

    def clear(self, name: str) -> None:
        current = self._query(name)
        if self._is_own(current.path):
            if self._is_own_active(current):
                path, source = self._load_previous(name)
                if current.source is None:
                    source = None
            else:
                # Our path is set but unused; keep the source the user selected since.
                path, source = "", current.source
            self._set(name, path, source)
            self._previous_path(name).unlink(missing_ok=True)
        # Otherwise nothing of ours is set; leave the user's own color setup alone.
        self._remember(name, "")

    def applied_path(self, name: str) -> str:
        return self._applied_paths.get(name, "")

    def profile_path(self, name: str, values: RGBValues) -> Path:
        # A new file name per setting makes KWin load the new content.
        parts = (
            ("r", values.red),
            ("g", values.green),
            ("b", values.blue),
            ("c", values.contrast),
            ("gm", values.gamma),
            ("sat", values.saturation),
        )
        suffix = "-".join(f"{key}{int(round(value * 1000.0))}" for key, value in parts)
        return self._profile_dir() / f"{_safe_name(name)}-{suffix}.icc"

    def _remember(self, name: str, path: str) -> None:
        """Track the applied profile and delete the one it replaced."""
        previous = self._applied_paths.pop(name, "")
        if path:
            self._applied_paths[name] = path
        if previous and previous != path:
            try:
                Path(previous).unlink(missing_ok=True)
            except OSError:
                pass  # A leftover profile is harmless.

    @staticmethod
    def _kwin_version() -> tuple[int, ...]:
        try:
            match = re.search(r"(\d+)\.(\d+)", _run(["kwin_wayland", "--version"]))
        except RuntimeError:
            return (0,)
        return (int(match[1]), int(match[2])) if match else (0,)

    def _doctor(self, *args: str) -> str:
        return _run(["kscreen-doctor", *args])

    def _outputs(self) -> list[dict]:
        try:
            return json.loads(self._doctor("-j")).get("outputs", [])
        except ValueError as exc:
            raise RuntimeError("Could not parse kscreen-doctor output") from exc

    def _query(self, name: str) -> ColorState:
        for output in self._outputs():
            if output.get("name") == name:
                return ColorState(
                    icc_capable="iccProfilePath" in output,
                    path=str(output.get("iccProfilePath", "")),
                    source=parse_profile_source(self._doctor("-o"), name),
                    hdr=bool(output.get("hdr", False)),
                    wcg=bool(output.get("wcg", False)),
                )
        raise RuntimeError(f"Output {name} not found in KScreen")

    def _set(self, name: str, path: str, source: str | None) -> None:
        # KWin ignores the ICC path unless the profile source is also "ICC" (Plasma 6.1+).
        args = [f"output.{name}.iccprofile.{path}"]
        if source is not None:
            args.append(f"output.{name}.colorProfileSource.{source}")

        for _attempt in range(2):
            self._doctor(*args)
            actual = self._query(name)
            if (actual.path, actual.source) == (path, source):
                return
        raise RuntimeError(
            f"KWin did not accept the color profile: expected '{path}' ({source}), "
            f"but it reports '{actual.path}' ({actual.source})"
        )

    @staticmethod
    def _profile_dir() -> Path:
        return Path.home() / ".config" / "linux-rgb-monitor" / "icc"

    def _is_own(self, path: str) -> bool:
        return bool(path) and Path(path).parent == self._profile_dir()

    def _is_own_active(self, current: ColorState) -> bool:
        return self._is_own(current.path) and current.source in (None, "ICC")

    def _previous_path(self, name: str) -> Path:
        return self._profile_dir() / f"{_safe_name(name)}.previous.json"

    def _save_previous(self, name: str, current: ColorState) -> None:
        path = "" if self._is_own(current.path) else current.path
        target = self._previous_path(name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({"path": path, "source": current.source}), encoding="utf-8")

    def _load_previous(self, name: str) -> tuple[str, str]:
        try:
            saved = json.loads(self._previous_path(name).read_text(encoding="utf-8"))
            path, source = str(saved.get("path") or ""), saved.get("source")
        except (OSError, ValueError, AttributeError):
            path, source = "", None
        if path and not Path(path).is_file():
            path = ""
        if source not in PROFILE_SOURCES or (source == "ICC" and not path):
            source = "sRGB"
        return path, source
