"""Discovers outputs and routes adjustments to the backend that can apply them."""
from __future__ import annotations

import os
import struct
import tempfile
from dataclasses import dataclass
from typing import Callable

from pywayland.client import Display
from pywayland.protocol.wayland import WlOutput, WlRegistry

from . import gnome_saturation
from .color import is_neutral, rgb_curves
from .kscreen import KScreenBackend
from .models import OutputInfo, RGBValues
from .mutter import MutterBackend
from .protocols import ZwlrGammaControlManagerV1


@dataclass
class _OutputState:
    info: OutputInfo
    output_proxy: object
    gamma_proxy: object | None = None


class WaylandGammaController:
    def __init__(self) -> None:
        self.error_message = ""
        self.kscreen = KScreenBackend()
        self.mutter = MutterBackend()
        self._display: Display | None = None
        self._gamma_manager = None
        self._outputs: dict[int, _OutputState] = {}

    # Connection

    def connect(self) -> bool:
        """Discover outputs and pick a backend. Safe to call again to refresh."""
        self.shutdown()
        self.error_message = ""
        try:
            self._display = Display()
            self._display.connect()
            registry = self._display.get_registry()
            registry.dispatcher["global"] = self._on_global
            registry.dispatcher["global_remove"] = self._on_global_remove
            self._display.roundtrip()
            self._display.roundtrip()
        except Exception as exc:
            self.error_message = f"Wayland connection failed: {exc}"
            return False

        if self._gamma_manager is not None:
            self._acquire_gamma_controls()
        else:
            self._enable_fallback()
        return True

    def get_fd(self) -> int | None:
        return self._display.get_fd() if self._display is not None else None

    def dispatch(self) -> None:
        """Handle compositor events; call when the file descriptor is readable."""
        if self._display is not None:
            self._display.dispatch(block=True)

    def shutdown(self) -> None:
        for name in list(self._outputs):
            self._on_global_remove(None, name)
        for resource, release in ((self._gamma_manager, "destroy"), (self._display, "disconnect")):
            try:
                if resource is not None:
                    getattr(resource, release)()
            except Exception:
                pass  # Best effort: the compositor may already be gone.
        self._gamma_manager = None
        self._display = None
        self.mutter.close()

    def _on_global(self, registry: WlRegistry, name: int, interface: str, version: int) -> None:
        if interface == "zwlr_gamma_control_manager_v1":
            self._gamma_manager = registry.bind(name, ZwlrGammaControlManagerV1, 1)
        elif interface == "wl_output":
            output = registry.bind(name, WlOutput, min(version, WlOutput.version))
            info = OutputInfo(name=f"Output {name}")
            self._outputs[name] = _OutputState(info=info, output_proxy=output)

            def on_geometry(_output, _x, _y, _width, _height, _subpixel, make, model, _transform) -> None:
                info.make, info.model = make, model

            output.dispatcher["name"] = lambda _output, value: setattr(info, "name", value)
            output.dispatcher["description"] = lambda _output, value: setattr(info, "description", value)
            output.dispatcher["geometry"] = on_geometry

    def _on_global_remove(self, _registry: WlRegistry | None, name: int) -> None:
        state = self._outputs.pop(name, None)
        if state is None:
            return
        for proxy, release in ((state.gamma_proxy, "destroy"), (state.output_proxy, "release")):
            try:
                if hasattr(proxy, release):
                    getattr(proxy, release)()
            except Exception:
                pass  # Best effort: the object may already be gone.

    # Backend selection

    def _acquire_gamma_controls(self) -> None:
        for state in self._outputs.values():
            info = state.info
            info.backend = "gamma"

            def on_failed(_control, info: OutputInfo = info) -> None:
                info.conflict = "Gamma control failed (another app may have exclusive control)"

            try:
                control = self._gamma_manager.get_gamma_control(state.output_proxy)
                control.dispatcher["gamma_size"] = lambda _control, size, info=info: setattr(info, "gamma_size", size)
                control.dispatcher["failed"] = on_failed
                state.gamma_proxy = control
            except Exception as exc:
                info.conflict = f"Failed to acquire gamma control: {exc}"

        self._display.roundtrip()
        for state in self._outputs.values():
            if state.info.gamma_size <= 0 and not state.info.conflict:
                state.info.conflict = "No gamma ramp available for this output"

    def _enable_fallback(self) -> None:
        desktop = f"{os.environ.get('XDG_CURRENT_DESKTOP', '')} {os.environ.get('DESKTOP_SESSION', '')}".lower()
        prefer_kde = "gnome" not in desktop and ("kde" in desktop or "plasma" in desktop)
        candidates: list[tuple[str, Callable]] = [
            ("mutter", self.mutter.load_outputs),
            ("icc", self.kscreen.load_outputs),
        ]
        if prefer_kde:
            candidates.reverse()

        reasons: list[str] = []
        for backend, load_outputs in candidates:
            try:
                available = load_outputs()
            except Exception as exc:
                reasons.append(str(exc))
                continue
            matches = [state.info for state in self._outputs.values() if state.info.name in available]
            if not matches:
                continue
            for info in matches:
                info.backend = backend
                if backend == "mutter":
                    info.gamma_size = available[info.name]
            break
        else:
            self.error_message = " ".join(["This desktop offers no supported color control.", *reasons])

        for state in self._outputs.values():
            if state.info.backend == "none":
                state.info.conflict = "Color control is unavailable for this output"

    # Adjustments

    def list_outputs(self) -> list[OutputInfo]:
        return sorted((state.info for state in self._outputs.values()), key=lambda info: info.name)

    def apply(self, output_name: str, values: RGBValues) -> str:
        """Apply values to one output. Returns an error message, or "" on success."""
        state = self._find_output(output_name)
        if state is None:
            return f"Unknown output: {output_name}"
        info = state.info
        if info.conflict:
            return info.conflict
        try:
            if info.backend == "icc":
                self.kscreen.apply(output_name, values)
            elif info.backend == "mutter":
                self.mutter.apply(output_name, info.gamma_size, values)
            else:
                self._apply_gamma_ramp(state, values)
        except Exception as exc:
            return str(exc) or type(exc).__name__
        return ""

    def apply_all(self, values_by_output: dict[str, RGBValues]) -> list[str]:
        """Apply several outputs and return one message per failure."""
        errors: list[str] = []
        for output_name, values in values_by_output.items():
            message = self.apply(output_name, values)
            if message:
                errors.append(f"{output_name}: {message}")
        return errors

    def _apply_gamma_ramp(self, state: _OutputState, values: RGBValues) -> None:
        size = state.info.gamma_size
        table = b"".join(struct.pack(f"<{size}H", *curve) for curve in rgb_curves(size, values))
        with tempfile.TemporaryFile() as ramp:
            ramp.write(table)
            ramp.flush()
            ramp.seek(0)
            state.gamma_proxy.set_gamma(ramp.fileno())
            self._display.flush()

    def _find_output(self, output_name: str) -> _OutputState | None:
        return next((state for state in self._outputs.values() if state.info.name == output_name), None)

    # Information for the UI

    def saturation_unavailable_reason(self, output_name: str) -> str:
        """Return why real saturation cannot be applied, or "" if it can."""
        state = self._find_output(output_name)
        backend = state.info.backend if state is not None else "none"
        if backend == "icc":
            return "" if self.kscreen.supports_saturation else "Needs KDE Plasma 6.6 or newer"
        if backend == "mutter":
            if self.mutter.supports_saturation:
                return ""
            if gnome_saturation.is_installed():
                return "Log out and back in to finish setup, or check the GNOME Extensions app"
            return "Needs a small GNOME Shell extension"
        if backend == "gamma":
            return "Not supported by this compositor"
        return "Unavailable for this output"

    def extension_action(self, output_name: str) -> str:
        """Return "install", "update" or "" for the GNOME extension behind this output."""
        state = self._find_output(output_name)
        if state is None or state.info.backend != "mutter" or gnome_saturation.is_current():
            return ""
        return "update" if gnome_saturation.is_installed() else "install"

    def get_debug_snapshot(self, output_name: str, values: RGBValues) -> dict[str, str]:
        state = self._find_output(output_name)
        if state is None:
            return {"output": output_name, "error": "Output not found"}
        info = state.info
        snapshot = {
            "output": output_name,
            "backend": info.backend,
            "gamma_size": str(info.gamma_size),
            "conflict": info.conflict or "none",
            "rgb": f"R {values.red:.3f}, G {values.green:.3f}, B {values.blue:.3f}",
            "contrast": f"{values.contrast:.3f}",
            "gamma": f"{values.gamma:.3f}",
            "saturation": f"{values.saturation:.3f}",
            "saturation_support": self.saturation_unavailable_reason(output_name) or "yes",
            "neutral": str(is_neutral(values)),
        }
        if info.backend == "icc":
            snapshot["applied_icc_path"] = self.kscreen.applied_path(output_name) or "none"
        return snapshot
