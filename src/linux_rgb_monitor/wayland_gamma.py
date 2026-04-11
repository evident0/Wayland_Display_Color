from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from dbus_next import Message, MessageType
from dbus_next.glib import MessageBus
from pywayland.client import Display
from pywayland.protocol.wayland import WlOutput, WlRegistry

from .models import OutputInfo, RGBValues
from .protocols import ZwlrGammaControlManagerV1


KSCREEN_TIMEOUT_SECONDS = 8
COLORMGR_TIMEOUT_SECONDS = 8
DDCUTIL_TIMEOUT_SECONDS = 8
LUMA_WEIGHTS = (0.2126, 0.7152, 0.0722)
MUTTER_SERVICE = "org.gnome.Mutter.DisplayConfig"
MUTTER_PATH = "/org/gnome/Mutter/DisplayConfig"
MUTTER_IFACE = "org.gnome.Mutter.DisplayConfig"
DBUS_PROPS_IFACE = "org.freedesktop.DBus.Properties"
DDC_VCP_BRIGHTNESS = 0x10
DDC_VCP_RED_GAIN = 0x16
DDC_VCP_GREEN_GAIN = 0x18
DDC_VCP_BLUE_GAIN = 0x1A


@dataclass
class _OutputState:
    info: OutputInfo
    output_proxy: object
    gamma_proxy: object | None = None


class WaylandGammaController:
    def __init__(self) -> None:
        self._display: Display | None = None
        self._registry = None
        self._gamma_manager = None
        self._outputs: dict[int, _OutputState] = {}
        self._kscreen_outputs: dict[str, int] = {}
        self._ddc_display_by_connector: dict[str, int] = {}
        self._ddc_display_by_output: dict[str, int] = {}
        self._ddc_rgb_baseline_by_output: dict[str, tuple[int, int, int]] = {}
        self._ddc_rgb_max_by_output: dict[str, tuple[int, int, int]] = {}
        self._ddc_brightness_max_by_output: dict[str, int] = {}
        self._colord_devices_by_connector: dict[str, str] = {}
        self._colord_device_by_output: dict[str, str] = {}
        self._colord_baseline_profile_by_output: dict[str, str] = {}
        self._colord_baseline_profile_path_by_output: dict[str, str] = {}
        self._last_icc_path_by_output: dict[str, str] = {}
        self._reported_brightness_by_output: dict[str, int] = {}
        self._last_requested_brightness_by_output: dict[str, int] = {}
        self._mutter_crtc_by_output: dict[str, int] = {}
        self._mutter_gamma_size_by_output: dict[str, int] = {}
        self._mutter_backlight_range_by_output: dict[str, tuple[int, int]] = {}
        self._mutter_backlight_serial: int | None = None
        self._mutter_bus: MessageBus | None = None
        self.error_message = ""

    def connect(self) -> bool:
        self.error_message = ""

        desktop_hint = " ".join(
            [
                os.environ.get("XDG_CURRENT_DESKTOP", ""),
                os.environ.get("DESKTOP_SESSION", ""),
            ]
        ).lower()
        prefer_kde_fallback = "kde" in desktop_hint or "plasma" in desktop_hint
        prefer_gnome_fallback = "gnome" in desktop_hint

        self._kscreen_outputs = {}
        self._ddc_display_by_connector = {}
        self._ddc_display_by_output = {}
        self._ddc_rgb_baseline_by_output = {}
        self._ddc_rgb_max_by_output = {}
        self._ddc_brightness_max_by_output = {}
        self._colord_devices_by_connector = {}
        self._colord_device_by_output = {}
        self._colord_baseline_profile_by_output = {}
        self._colord_baseline_profile_path_by_output = {}
        self._mutter_crtc_by_output = {}
        self._mutter_gamma_size_by_output = {}
        self._mutter_backlight_range_by_output = {}
        self._mutter_backlight_serial = None

        if prefer_kde_fallback:
            self._ddc_display_by_connector = self._load_ddc_output_map()
            self._kscreen_outputs = self._load_kscreen_output_map()
        elif prefer_gnome_fallback:
            self._load_mutter_output_map()
            if not self._mutter_crtc_by_output:
                self._colord_devices_by_connector = self._load_colord_output_map()
        else:
            self._colord_devices_by_connector = self._load_colord_output_map()
            if not self._colord_devices_by_connector:
                self._kscreen_outputs = self._load_kscreen_output_map()

        try:
            self._display = Display()
            self._display.connect()
            self._registry = self._display.get_registry()
            self._registry.dispatcher["global"] = self._on_global
            self._registry.dispatcher["global_remove"] = self._on_global_remove
            self._display.roundtrip()
            self._display.roundtrip()
            self._ensure_gamma_controls()

            if self._gamma_manager is None:
                mutter_fallback_count = 0
                colord_fallback_count = 0
                kde_fallback_count = 0
                ddc_fallback_count = 0

                if prefer_gnome_fallback:
                    if not self._mutter_crtc_by_output:
                        self._load_mutter_output_map()
                    if self._mutter_crtc_by_output:
                        mutter_fallback_count = self._enable_mutter_fallback_for_outputs()
                    if mutter_fallback_count == 0:
                        if not self._colord_devices_by_connector:
                            self._colord_devices_by_connector = self._load_colord_output_map()
                        if self._colord_devices_by_connector:
                            colord_fallback_count = self._enable_colord_fallback_for_outputs()
                    if mutter_fallback_count == 0 and colord_fallback_count == 0:
                        if not self._kscreen_outputs:
                            self._kscreen_outputs = self._load_kscreen_output_map()
                        if self._kscreen_outputs:
                            kde_fallback_count = self._enable_icc_fallback_for_outputs()
                elif prefer_kde_fallback:
                    if self._ddc_display_by_connector:
                        ddc_fallback_count = self._enable_ddc_fallback_for_outputs()
                    if ddc_fallback_count == 0 and self._kscreen_outputs:
                        kde_fallback_count = self._enable_icc_fallback_for_outputs()
                    if ddc_fallback_count == 0 and kde_fallback_count == 0:
                        self._load_mutter_output_map()
                        if self._mutter_crtc_by_output:
                            mutter_fallback_count = self._enable_mutter_fallback_for_outputs()
                    if ddc_fallback_count == 0 and kde_fallback_count == 0 and mutter_fallback_count == 0:
                        if not self._colord_devices_by_connector:
                            self._colord_devices_by_connector = self._load_colord_output_map()
                        if self._colord_devices_by_connector:
                            colord_fallback_count = self._enable_colord_fallback_for_outputs()
                else:
                    self._load_mutter_output_map()
                    if self._mutter_crtc_by_output:
                        mutter_fallback_count = self._enable_mutter_fallback_for_outputs()
                    if mutter_fallback_count == 0 and self._kscreen_outputs:
                        kde_fallback_count = self._enable_icc_fallback_for_outputs()
                    if mutter_fallback_count == 0 and kde_fallback_count == 0:
                        if not self._ddc_display_by_connector:
                            self._ddc_display_by_connector = self._load_ddc_output_map()
                        if self._ddc_display_by_connector:
                            ddc_fallback_count = self._enable_ddc_fallback_for_outputs()
                    if mutter_fallback_count == 0 and kde_fallback_count == 0 and ddc_fallback_count == 0:
                        if not self._colord_devices_by_connector:
                            self._colord_devices_by_connector = self._load_colord_output_map()
                        if self._colord_devices_by_connector:
                            colord_fallback_count = self._enable_colord_fallback_for_outputs()

                if mutter_fallback_count > 0:
                    self.error_message = (
                        "Gamma protocol unavailable; using Mutter DisplayConfig fallback backend "
                        "(GNOME D-Bus gamma control)."
                    )
                elif kde_fallback_count > 0:
                    self.error_message = (
                        "Gamma protocol unavailable; using KScreen ICC fallback backend "
                        "(coarse profile-based RGB control)."
                    )
                elif ddc_fallback_count > 0:
                    self.error_message = (
                        "Gamma protocol unavailable; using ddcutil DDC/CI fallback backend "
                        "(hardware monitor RGB gain control)."
                    )
                elif colord_fallback_count > 0:
                    self.error_message = (
                        "Gamma protocol unavailable; using colord ICC fallback backend "
                        "(coarse profile-based RGB control; brightness is unchanged on this backend)."
                    )
                else:
                    self.error_message = (
                        "Compositor does not expose zwlr_gamma_control_manager_v1 and no fallback backend "
                        "could be enabled (ddcutil, KScreen, and colord unavailable)."
                    )
                    for state in self._outputs.values():
                        state.info.supported = False
                        if not state.info.conflict:
                            state.info.conflict = "Gamma control protocol unavailable"
            return True
        except Exception as exc:
            self.error_message = f"Wayland connection failed: {exc}"
            return False

    def _on_global(self, registry: WlRegistry, name: int, interface: str, version: int) -> None:
        if interface == "wl_output":
            bind_version = min(version, WlOutput.version)
            output = registry.bind(name, WlOutput, bind_version)
            info = OutputInfo(
                wl_name=name,
                name=f"Output {name}",
                description="",
                make="",
                model="",
                version=bind_version,
            )
            state = _OutputState(info=info, output_proxy=output)
            self._outputs[name] = state

            output.dispatcher["name"] = lambda _obj, output_name, wl_name=name: self._on_output_name(wl_name, output_name)
            output.dispatcher["description"] = (
                lambda _obj, description, wl_name=name: self._on_output_description(wl_name, description)
            )
            output.dispatcher["geometry"] = (
                lambda _obj, _x, _y, _pw, _ph, _sub, make, model, _tr, wl_name=name: self._on_output_geometry(
                    wl_name, make, model
                )
            )
        elif interface == "zwlr_gamma_control_manager_v1":
            self._gamma_manager = registry.bind(name, ZwlrGammaControlManagerV1, min(version, 1))

    def _on_global_remove(self, _registry: WlRegistry, name: int) -> None:
        state = self._outputs.pop(name, None)
        if state is None:
            return
        try:
            if state.gamma_proxy is not None:
                state.gamma_proxy.destroy()
        except Exception:
            pass
        try:
            if hasattr(state.output_proxy, "release"):
                state.output_proxy.release()
        except Exception:
            pass

    def _on_output_name(self, wl_name: int, output_name: str) -> None:
        state = self._outputs.get(wl_name)
        if state is not None:
            state.info.name = output_name
            if output_name in self._kscreen_outputs:
                state.info.output_id = self._kscreen_outputs[output_name]

    def _on_output_description(self, wl_name: int, description: str) -> None:
        state = self._outputs.get(wl_name)
        if state is not None:
            state.info.description = description

    def _on_output_geometry(self, wl_name: int, make: str, model: str) -> None:
        state = self._outputs.get(wl_name)
        if state is not None:
            state.info.make = make
            state.info.model = model

    def _ensure_gamma_controls(self) -> None:
        if self._gamma_manager is None:
            return

        for wl_name, state in self._outputs.items():
            if state.gamma_proxy is not None:
                continue
            try:
                control = self._gamma_manager.get_gamma_control(state.output_proxy)
                control.dispatcher["gamma_size"] = lambda _obj, size, key=wl_name: self._on_gamma_size(key, size)
                control.dispatcher["failed"] = lambda _obj, key=wl_name: self._on_gamma_failed(key)
                state.gamma_proxy = control
            except Exception as exc:
                state.info.conflict = f"Failed to acquire gamma control: {exc}"

        if self._display is not None:
            self._display.roundtrip()

        for state in self._outputs.values():
            state.info.backend = "gamma"
            state.info.supported = bool(state.info.gamma_size > 0 and not state.info.conflict)
            if state.info.gamma_size <= 0 and not state.info.conflict:
                state.info.conflict = "No gamma ramp available for this output"

    def _on_gamma_size(self, wl_name: int, size: int) -> None:
        state = self._outputs.get(wl_name)
        if state is None:
            return
        state.info.gamma_size = int(size)
        state.info.supported = size > 0 and not bool(state.info.conflict)

    def _on_gamma_failed(self, wl_name: int) -> None:
        state = self._outputs.get(wl_name)
        if state is None:
            return
        state.info.supported = False
        state.info.conflict = "Gamma control failed (another app may have exclusive control)"

    def poll(self) -> None:
        if self._display is None:
            return
        try:
            self._display.dispatch(block=False)
        except Exception:
            pass

    def list_outputs(self) -> list[OutputInfo]:
        outputs = [state.info for state in self._outputs.values()]
        outputs.sort(key=lambda item: item.name)
        return outputs

    def apply(self, output_name: str, values: RGBValues) -> tuple[bool, str]:
        values = values.clamp()
        state = self._find_output(output_name)
        if state is None:
            return False, f"Unknown output: {output_name}"

        if state.info.backend == "icc":
            return self._apply_via_icc(state, values)
        if state.info.backend == "mutter":
            return self._apply_via_mutter(state, values)
        if state.info.backend == "ddc":
            return self._apply_via_ddc(state, values)
        if state.info.backend == "colord":
            return self._apply_via_colord(state, values)

        if state.gamma_proxy is None:
            return False, "Gamma control unavailable for output"
        if state.info.gamma_size <= 0:
            return False, "Output gamma size not available"
        if state.info.conflict:
            return False, state.info.conflict

        fd = self._create_gamma_fd(state.info.gamma_size, values)
        try:
            state.gamma_proxy.set_gamma(fd)
            if self._display is not None:
                self._display.flush()
            return True, ""
        except Exception as exc:
            state.info.conflict = f"Failed to apply gamma: {exc}"
            state.info.supported = False
            return False, state.info.conflict
        finally:
            os.close(fd)

    def apply_all(self, values_by_output: dict[str, RGBValues]) -> list[str]:
        errors: list[str] = []
        for output_name, values in values_by_output.items():
            ok, message = self.apply(output_name, values)
            if not ok and message:
                errors.append(f"{output_name}: {message}")
        return errors

    def apply_state(self, output_name: str, values: RGBValues, brightness: int) -> tuple[bool, str]:
        ok_color, msg_color = self.apply(output_name, values)
        ok_brightness, msg_brightness = self.set_brightness(output_name, brightness)
        if ok_color and ok_brightness:
            return True, ""
        messages = [message for message in [msg_color, msg_brightness] if message]
        return False, " | ".join(messages)

    def apply_all_state(self, values_by_output: dict[str, RGBValues], brightness_by_output: dict[str, int]) -> list[str]:
        errors: list[str] = []
        outputs = set(values_by_output.keys()) | set(brightness_by_output.keys())
        for output_name in outputs:
            values = values_by_output.get(output_name, RGBValues())
            brightness = brightness_by_output.get(output_name, 100)
            ok, message = self.apply_state(output_name, values, brightness)
            if not ok and message:
                errors.append(f"{output_name}: {message}")
        return errors

    def reset_output(self, output_name: str) -> tuple[bool, str]:
        state = self._find_output(output_name)
        if state is None:
            return False, f"Unknown output: {output_name}"
        if state.info.backend == "icc":
            return self._clear_icc_profile(state)
        if state.info.backend == "mutter":
            return self._reset_mutter_gamma(state)
        if state.info.backend == "ddc":
            return self._reset_ddc_values(state)
        if state.info.backend == "colord":
            return self._clear_colord_profile(state)
        return self.apply(output_name, RGBValues())

    def backend_requires_neutral_profile(self, output_name: str) -> bool:
        state = self._find_output(output_name)
        if state is None:
            return False
        return state.info.backend == "gamma"

    def reset_all(self) -> list[str]:
        errors: list[str] = []
        for info in self.list_outputs():
            ok, message = self.reset_output(info.name)
            if not ok and message:
                errors.append(f"{info.name}: {message}")
        return errors

    def _find_output(self, output_name: str) -> _OutputState | None:
        for state in self._outputs.values():
            if state.info.name == output_name:
                return state
        return None

    def _create_gamma_fd(self, size: int, values: RGBValues) -> int:
        if size <= 0:
            raise ValueError("Gamma size must be > 0")

        with tempfile.TemporaryFile() as temp:
            table = self._build_gamma_table(size, values)
            temp.write(table)
            temp.flush()
            return os.dup(temp.fileno())

    @staticmethod
    def _build_gamma_table(size: int, values: RGBValues) -> bytes:
        if size == 1:
            base = [65535]
        else:
            base = [int(round((index / (size - 1)) * 65535.0)) for index in range(size)]

        def scale_channel(multiplier: float) -> bytes:
            return b"".join(
                struct.pack("<H", max(0, min(65535, int(round(value * multiplier))))) for value in base
            )

        return scale_channel(values.red) + scale_channel(values.green) + scale_channel(values.blue)

    def _ensure_mutter_bus(self) -> MessageBus:
        if self._mutter_bus is None:
            self._mutter_bus = MessageBus().connect_sync()
        return self._mutter_bus

    def _call_mutter(self, member: str, signature: str = "", body: list[object] | None = None) -> Message:
        if body is None:
            body = []
        bus = self._ensure_mutter_bus()
        return bus.call_sync(
            Message(
                destination=MUTTER_SERVICE,
                path=MUTTER_PATH,
                interface=MUTTER_IFACE,
                member=member,
                signature=signature,
                body=body,
            )
        )

    def _load_mutter_output_map(self) -> int:
        self._mutter_crtc_by_output = {}
        self._mutter_gamma_size_by_output = {}
        self._mutter_backlight_range_by_output = {}
        self._mutter_backlight_serial = None

        try:
            reply = self._call_mutter("GetResources")
            if reply.message_type != MessageType.METHOD_RETURN or not reply.body:
                return 0

            serial = int(reply.body[0])
            outputs = reply.body[2]
            loaded = 0

            for output in outputs:
                if len(output) < 5:
                    continue
                output_name = str(output[4])
                output_crtc = int(output[2])
                if output_crtc < 0:
                    continue

                gamma_reply = self._call_mutter("GetCrtcGamma", "uu", [serial, output_crtc])
                if gamma_reply.message_type != MessageType.METHOD_RETURN or len(gamma_reply.body) != 3:
                    continue

                red_table = gamma_reply.body[0]
                gamma_size = len(red_table)
                if gamma_size <= 0:
                    continue

                self._mutter_crtc_by_output[output_name] = output_crtc
                self._mutter_gamma_size_by_output[output_name] = gamma_size
                loaded += 1

            self._refresh_mutter_backlight_state()
            return loaded
        except Exception:
            return 0

    def _refresh_mutter_backlight_state(self) -> None:
        try:
            self._mutter_backlight_range_by_output = {}
            bus = self._ensure_mutter_bus()
            reply = bus.call_sync(
                Message(
                    destination=MUTTER_SERVICE,
                    path=MUTTER_PATH,
                    interface=DBUS_PROPS_IFACE,
                    member="Get",
                    signature="ss",
                    body=[MUTTER_IFACE, "Backlight"],
                )
            )
            if reply.message_type != MessageType.METHOD_RETURN or not reply.body:
                return
            variant = reply.body[0]
            payload = getattr(variant, "value", None)
            if not isinstance(payload, list) or len(payload) != 2:
                return

            serial = int(payload[0])
            entries = payload[1]
            if not isinstance(entries, list):
                return

            self._mutter_backlight_serial = serial
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                connector_var = entry.get("connector")
                active_var = entry.get("active")
                min_var = entry.get("min")
                max_var = entry.get("max")
                value_var = entry.get("value")

                connector = str(getattr(connector_var, "value", ""))
                active = bool(getattr(active_var, "value", False))
                min_level = int(getattr(min_var, "value", 0))
                max_level = int(getattr(max_var, "value", 0))
                value_level = int(getattr(value_var, "value", max_level))
                if not connector or not active or max_level <= min_level:
                    continue

                self._mutter_backlight_range_by_output[connector] = (min_level, max_level)
                ratio = (value_level - min_level) / float(max_level - min_level)
                percent = int(round(max(0.0, min(1.0, ratio)) * 100.0))
                self._reported_brightness_by_output[connector] = percent
        except Exception:
            return

    def _load_kscreen_output_map(self) -> dict[str, int]:
        try:
            result = self._run_kscreen(["-j"])
            payload = json.loads(result.stdout)
            outputs = payload.get("outputs", [])
            mapping: dict[str, int] = {}
            for output in outputs:
                name = output.get("name")
                output_id = output.get("id")
                if isinstance(name, str) and isinstance(output_id, int):
                    mapping[name] = output_id
                    try:
                        brightness_raw = float(output.get("brightness", 1.0))
                    except (TypeError, ValueError):
                        brightness_raw = 1.0
                    brightness_percent = int(round(max(0.0, min(1.0, brightness_raw)) * 100.0))
                    self._reported_brightness_by_output[name] = brightness_percent
            return mapping
        except FileNotFoundError:
            self.error_message = "kscreen-doctor is not installed; KDE fallback backend is unavailable"
            return {}
        except subprocess.CalledProcessError as exc:
            stderr = (exc.stderr or "").strip()
            self.error_message = stderr or "Failed to query KScreen outputs"
            return {}
        except subprocess.TimeoutExpired:
            self.error_message = "Timed out while querying KScreen outputs"
            return {}
        except json.JSONDecodeError:
            self.error_message = "Failed to parse kscreen-doctor JSON output"
            return {}
        except Exception:
            return {}

    @staticmethod
    def _parse_ddcutil_detect_connectors(raw_output: str) -> dict[str, int]:
        mapping: dict[str, int] = {}
        current_display: int | None = None

        for line in raw_output.splitlines():
            stripped = line.strip()
            display_match = re.match(r"Display\s+(\d+)", stripped)
            if display_match:
                current_display = int(display_match.group(1))
                continue

            if current_display is None:
                continue

            if "/sys/bus/i2c/devices/" in stripped and "/name:" in stripped:
                connector_hint = stripped.split(":", 1)[1].strip()
                connector_match = re.search(r"card\d+-(.+)", connector_hint)
                if connector_match:
                    connector_name = connector_match.group(1).strip()
                    if connector_name:
                        mapping[connector_name] = current_display

        return mapping

    @staticmethod
    def _parse_ddcutil_getvcp_brief(raw_output: str) -> dict[int, tuple[int, int]]:
        values: dict[int, tuple[int, int]] = {}
        for line in raw_output.splitlines():
            match = re.match(r"^VCP\s+([0-9A-Fa-f]{2})\s+C\s+(\d+)\s+(\d+)$", line.strip())
            if not match:
                continue
            code = int(match.group(1), 16)
            current = int(match.group(2))
            maximum = int(match.group(3))
            values[code] = (current, maximum)
        return values

    def _load_ddc_output_map(self) -> dict[str, int]:
        try:
            result = self._run_ddcutil(["detect", "--verbose"])
            return self._parse_ddcutil_detect_connectors(result.stdout)
        except FileNotFoundError:
            return {}
        except subprocess.CalledProcessError:
            return {}
        except subprocess.TimeoutExpired:
            return {}
        except Exception:
            return {}

    def _ddc_get_vcp_values(self, display_id: int, feature_codes: list[int]) -> dict[int, tuple[int, int]]:
        command = ["--display", str(display_id), "getvcp"]
        command.extend([f"{feature_code:02x}" for feature_code in feature_codes])
        command.append("--brief")
        result = self._run_ddcutil(command)
        return self._parse_ddcutil_getvcp_brief(result.stdout)

    def _ddc_set_vcp_values(self, display_id: int, values: list[tuple[int, int]]) -> None:
        command = ["--display", str(display_id), "setvcp"]
        for feature_code, value in values:
            command.extend([f"{feature_code:02x}", str(int(value))])
        self._run_ddcutil(command)

    @staticmethod
    def _parse_colormgr_blocks(raw_output: str) -> list[dict[str, object]]:
        blocks: list[dict[str, object]] = []
        current: dict[str, object] = {}

        for line in raw_output.splitlines():
            if not line.strip():
                if current:
                    blocks.append(current)
                    current = {}
                continue
            if ":" not in line:
                continue
            key, value = line.split(":", 1)
            key = key.strip()
            value = value.strip()
            if key == "Metadata":
                metadata = current.setdefault("Metadata", {})
                if isinstance(metadata, dict) and "=" in value:
                    meta_key, meta_value = value.split("=", 1)
                    metadata[meta_key.strip()] = meta_value.strip()
                continue
            current[key] = value

        if current:
            blocks.append(current)
        return blocks

    def _load_colord_output_map(self) -> dict[str, str]:
        self._colord_devices_by_connector = {}
        self._colord_device_by_output = {}
        self._colord_baseline_profile_by_output = {}
        self._colord_baseline_profile_path_by_output = {}
        try:
            result = self._run_colormgr(["get-devices-by-kind", "display"])
            blocks = self._parse_colormgr_blocks(result.stdout)
            mapping: dict[str, str] = {}

            for block in blocks:
                object_path = str(block.get("Object Path", "")).strip()
                metadata = block.get("Metadata", {})
                if not object_path or not isinstance(metadata, dict):
                    continue
                connector_name = str(metadata.get("XRANDR_name", "")).strip()
                if connector_name:
                    mapping[connector_name] = object_path
            return mapping
        except FileNotFoundError:
            return {}
        except subprocess.CalledProcessError:
            return {}
        except subprocess.TimeoutExpired:
            return {}
        except Exception:
            return {}

    def _enable_icc_fallback_for_outputs(self) -> int:
        enabled = 0
        for state in self._outputs.values():
            if state.info.name in self._kscreen_outputs:
                state.info.backend = "icc"
                state.info.supported = True
                state.info.conflict = ""
                state.info.output_id = self._kscreen_outputs[state.info.name]
                enabled += 1
            else:
                state.info.backend = "none"
                state.info.supported = False
                if not state.info.conflict:
                    state.info.conflict = "No KScreen output mapping for fallback backend"
        return enabled

    def _enable_ddc_fallback_for_outputs(self) -> int:
        enabled = 0
        unique_display_ids = sorted(set(self._ddc_display_by_connector.values()))

        for state in self._outputs.values():
            output_name = state.info.name
            display_id = self._ddc_display_by_connector.get(output_name)
            if display_id is None and len(self._outputs) == 1 and len(unique_display_ids) == 1:
                display_id = unique_display_ids[0]

            if display_id is None:
                state.info.backend = "none"
                state.info.supported = False
                if not state.info.conflict:
                    state.info.conflict = "No ddcutil connector mapping for fallback backend"
                continue

            try:
                feature_values = self._ddc_get_vcp_values(
                    display_id,
                    [DDC_VCP_RED_GAIN, DDC_VCP_GREEN_GAIN, DDC_VCP_BLUE_GAIN, DDC_VCP_BRIGHTNESS],
                )
            except FileNotFoundError:
                state.info.backend = "none"
                state.info.supported = False
                state.info.conflict = "ddcutil command not found"
                continue
            except subprocess.CalledProcessError as exc:
                state.info.backend = "none"
                state.info.supported = False
                stderr = (exc.stderr or "").strip()
                state.info.conflict = stderr or "Failed to read ddcutil VCP values"
                continue
            except Exception as exc:
                state.info.backend = "none"
                state.info.supported = False
                state.info.conflict = f"Failed to query ddcutil backend: {exc}"
                continue

            if DDC_VCP_RED_GAIN not in feature_values:
                state.info.backend = "none"
                state.info.supported = False
                state.info.conflict = "Monitor does not expose DDC red gain control (VCP 0x16)"
                continue
            if DDC_VCP_GREEN_GAIN not in feature_values:
                state.info.backend = "none"
                state.info.supported = False
                state.info.conflict = "Monitor does not expose DDC green gain control (VCP 0x18)"
                continue
            if DDC_VCP_BLUE_GAIN not in feature_values:
                state.info.backend = "none"
                state.info.supported = False
                state.info.conflict = "Monitor does not expose DDC blue gain control (VCP 0x1A)"
                continue

            red_current, red_max = feature_values[DDC_VCP_RED_GAIN]
            green_current, green_max = feature_values[DDC_VCP_GREEN_GAIN]
            blue_current, blue_max = feature_values[DDC_VCP_BLUE_GAIN]
            if red_max <= 0 or green_max <= 0 or blue_max <= 0:
                state.info.backend = "none"
                state.info.supported = False
                state.info.conflict = "Monitor DDC gain feature range is invalid"
                continue

            self._ddc_display_by_output[output_name] = display_id
            self._ddc_rgb_baseline_by_output[output_name] = (red_current, green_current, blue_current)
            self._ddc_rgb_max_by_output[output_name] = (red_max, green_max, blue_max)

            brightness_value = feature_values.get(DDC_VCP_BRIGHTNESS)
            if brightness_value is not None:
                brightness_current, brightness_max = brightness_value
                if brightness_max > 0:
                    self._ddc_brightness_max_by_output[output_name] = brightness_max
                    reported = int(round((brightness_current / float(brightness_max)) * 100.0))
                    self._reported_brightness_by_output[output_name] = max(0, min(100, reported))

            state.info.backend = "ddc"
            state.info.supported = True
            state.info.conflict = ""
            enabled += 1

        return enabled

    def _enable_mutter_fallback_for_outputs(self) -> int:
        enabled = 0
        for state in self._outputs.values():
            output_name = state.info.name
            crtc = self._mutter_crtc_by_output.get(output_name)
            gamma_size = self._mutter_gamma_size_by_output.get(output_name, 0)
            if crtc is not None and gamma_size > 0:
                state.info.backend = "mutter"
                state.info.supported = True
                state.info.conflict = ""
                state.info.gamma_size = gamma_size
                enabled += 1
            else:
                state.info.backend = "none"
                state.info.supported = False
                if not state.info.conflict:
                    state.info.conflict = "No Mutter output mapping for fallback backend"
        return enabled

    def _enable_colord_fallback_for_outputs(self) -> int:
        enabled = 0
        unique_device_paths = sorted(set(self._colord_devices_by_connector.values()))

        for state in self._outputs.values():
            connector_name = state.info.name
            device_path = self._colord_devices_by_connector.get(connector_name, "")
            if not device_path and len(self._outputs) == 1 and len(unique_device_paths) == 1:
                device_path = unique_device_paths[0]

            if device_path:
                state.info.backend = "colord"
                state.info.supported = True
                state.info.conflict = ""
                self._colord_device_by_output[state.info.name] = device_path

                profile_ref, profile_path = self._get_colord_default_profile(device_path)
                if profile_ref:
                    self._colord_baseline_profile_by_output[state.info.name] = profile_ref
                if profile_path:
                    self._colord_baseline_profile_path_by_output[state.info.name] = profile_path
                enabled += 1
            else:
                state.info.backend = "none"
                state.info.supported = False
                if not state.info.conflict:
                    state.info.conflict = "No colord output mapping for fallback backend"

        return enabled

    def _apply_via_icc(self, state: _OutputState, values: RGBValues) -> tuple[bool, str]:
        if state.info.output_id is None:
            return False, "KScreen output id unavailable"

        if self._is_neutral(values):
            return self._clear_icc_profile(state)

        try:
            icc_path = self._write_icc_profile(state.info.name, values)
            self._run_kscreen([f"output.{state.info.name}.iccprofile.{icc_path}"])
            verified, verify_error = self._verify_icc_path(state.info.name, icc_path)
            if not verified:
                return False, verify_error

            previous_path = self._last_icc_path_by_output.get(state.info.name, "")
            self._last_icc_path_by_output[state.info.name] = icc_path
            self._remove_old_profile(previous_path, icc_path)
            return True, ""
        except FileNotFoundError:
            return False, "kscreen-doctor not found for KDE fallback backend"
        except subprocess.CalledProcessError as exc:
            stderr = (exc.stderr or "").strip()
            return False, stderr or "Failed to set ICC profile through kscreen-doctor"
        except Exception as exc:
            return False, f"Failed to apply ICC fallback: {exc}"

    @staticmethod
    def _gamma_curve_values(size: int, multiplier: float) -> list[int]:
        if size <= 0:
            return []
        if size == 1:
            base = [65535]
        else:
            base = [int(round((index / (size - 1)) * 65535.0)) for index in range(size)]
        m = max(0.0, min(1.0, float(multiplier)))
        return [max(0, min(65535, int(round(value * m)))) for value in base]

    def _apply_via_mutter(self, state: _OutputState, values: RGBValues) -> tuple[bool, str]:
        output_name = state.info.name
        crtc = self._mutter_crtc_by_output.get(output_name)
        gamma_size = self._mutter_gamma_size_by_output.get(output_name, 0)
        if crtc is None or gamma_size <= 0:
            return False, "Mutter CRTC mapping unavailable"

        values = values.clamp()
        red = self._gamma_curve_values(gamma_size, values.red)
        green = self._gamma_curve_values(gamma_size, values.green)
        blue = self._gamma_curve_values(gamma_size, values.blue)

        try:
            resources = self._call_mutter("GetResources")
            if resources.message_type != MessageType.METHOD_RETURN or not resources.body:
                return False, "Failed to query Mutter resources before applying gamma"
            serial = int(resources.body[0])
            reply = self._call_mutter("SetCrtcGamma", "uuaqaqaq", [serial, int(crtc), red, green, blue])
            if reply.message_type == MessageType.METHOD_RETURN:
                return True, ""
            return False, "Failed to apply gamma through Mutter DisplayConfig"
        except Exception as exc:
            return False, f"Failed to apply Mutter gamma fallback: {exc}"

    def _apply_via_ddc(self, state: _OutputState, values: RGBValues) -> tuple[bool, str]:
        output_name = state.info.name
        display_id = self._ddc_display_by_output.get(output_name)
        baseline = self._ddc_rgb_baseline_by_output.get(output_name)
        maxima = self._ddc_rgb_max_by_output.get(output_name)
        if display_id is None or baseline is None or maxima is None:
            return False, "ddcutil mapping unavailable for output"

        values = values.clamp()
        red_target = max(0, min(maxima[0], int(round(baseline[0] * values.red))))
        green_target = max(0, min(maxima[1], int(round(baseline[1] * values.green))))
        blue_target = max(0, min(maxima[2], int(round(baseline[2] * values.blue))))

        try:
            self._ddc_set_vcp_values(
                display_id,
                [
                    (DDC_VCP_RED_GAIN, red_target),
                    (DDC_VCP_GREEN_GAIN, green_target),
                    (DDC_VCP_BLUE_GAIN, blue_target),
                ],
            )
            verified = self._ddc_get_vcp_values(
                display_id,
                [DDC_VCP_RED_GAIN, DDC_VCP_GREEN_GAIN, DDC_VCP_BLUE_GAIN],
            )
            red_current = verified.get(DDC_VCP_RED_GAIN, (None, None))[0]
            green_current = verified.get(DDC_VCP_GREEN_GAIN, (None, None))[0]
            blue_current = verified.get(DDC_VCP_BLUE_GAIN, (None, None))[0]
            if red_current is None or green_current is None or blue_current is None:
                return False, "Verification failed after ddcutil apply: RGB gain values unavailable"
            if abs(red_current - red_target) > 1:
                return False, f"Verification failed after ddcutil apply: red {red_current} != {red_target}"
            if abs(green_current - green_target) > 1:
                return False, f"Verification failed after ddcutil apply: green {green_current} != {green_target}"
            if abs(blue_current - blue_target) > 1:
                return False, f"Verification failed after ddcutil apply: blue {blue_current} != {blue_target}"
            return True, ""
        except FileNotFoundError:
            return False, "ddcutil not found for KDE fallback backend"
        except subprocess.CalledProcessError as exc:
            stderr = (exc.stderr or "").strip()
            return False, stderr or "Failed to set monitor gains through ddcutil"
        except Exception as exc:
            return False, f"Failed to apply ddcutil fallback: {exc}"

    def _reset_mutter_gamma(self, state: _OutputState) -> tuple[bool, str]:
        return self._apply_via_mutter(state, RGBValues())

    def _reset_ddc_values(self, state: _OutputState) -> tuple[bool, str]:
        output_name = state.info.name
        display_id = self._ddc_display_by_output.get(output_name)
        baseline = self._ddc_rgb_baseline_by_output.get(output_name)
        if display_id is None or baseline is None:
            return False, "ddcutil mapping unavailable for output"
        try:
            self._ddc_set_vcp_values(
                display_id,
                [
                    (DDC_VCP_RED_GAIN, baseline[0]),
                    (DDC_VCP_GREEN_GAIN, baseline[1]),
                    (DDC_VCP_BLUE_GAIN, baseline[2]),
                ],
            )
            return True, ""
        except FileNotFoundError:
            return False, "ddcutil not found for KDE fallback backend"
        except subprocess.CalledProcessError as exc:
            stderr = (exc.stderr or "").strip()
            return False, stderr or "Failed to reset monitor gains through ddcutil"
        except Exception as exc:
            return False, f"Failed to reset ddcutil fallback: {exc}"

    def _apply_via_colord(self, state: _OutputState, values: RGBValues) -> tuple[bool, str]:
        device_path = self._colord_device_by_output.get(state.info.name, "")
        if not device_path:
            return False, "colord device mapping unavailable"

        if self._is_neutral(values):
            return self._clear_colord_profile(state)

        try:
            icc_path = self._write_icc_profile(state.info.name, values)
            profile_ref, _resolved_profile_path = self._ensure_colord_profile_for_path(icc_path)
            try:
                self._run_colormgr(["device-add-profile", device_path, profile_ref])
            except subprocess.CalledProcessError as exc:
                combined = f"{exc.stdout or ''}\n{exc.stderr or ''}".lower()
                if "already" not in combined:
                    raise
            self._run_colormgr(["device-make-profile-default", device_path, profile_ref])
            verified, verify_error = self._verify_colord_profile(device_path, profile_ref)
            if not verified:
                return False, verify_error

            previous_path = self._last_icc_path_by_output.get(state.info.name, "")
            self._last_icc_path_by_output[state.info.name] = icc_path
            self._remove_old_profile(previous_path, icc_path)
            return True, ""
        except FileNotFoundError:
            return False, "colormgr not found for colord fallback backend"
        except subprocess.CalledProcessError as exc:
            stderr = (exc.stderr or "").strip()
            return False, stderr or "Failed to set ICC profile through colormgr"
        except Exception as exc:
            return False, f"Failed to apply colord fallback: {exc}"

    def _clear_icc_profile(self, state: _OutputState) -> tuple[bool, str]:
        try:
            self._run_kscreen([f"output.{state.info.name}.iccprofile."])
            verified, verify_error = self._verify_icc_path(state.info.name, "")
            if not verified:
                self._run_kscreen([f"output.{state.info.name}.iccprofile."])
                verified, verify_error = self._verify_icc_path(state.info.name, "")
            if not verified:
                return False, verify_error
            previous_path = self._last_icc_path_by_output.pop(state.info.name, "")
            self._remove_old_profile(previous_path, "")
            return True, ""
        except FileNotFoundError:
            return False, "kscreen-doctor not found for KDE fallback backend"
        except subprocess.CalledProcessError as exc:
            stderr = (exc.stderr or "").strip()
            return False, stderr or "Failed to clear ICC profile through kscreen-doctor"
        except Exception as exc:
            return False, f"Failed to clear ICC profile: {exc}"

    def _clear_colord_profile(self, state: _OutputState) -> tuple[bool, str]:
        device_path = self._colord_device_by_output.get(state.info.name, "")
        if not device_path:
            return False, "colord device mapping unavailable"

        baseline_profile = self._colord_baseline_profile_by_output.get(state.info.name, "")
        if not baseline_profile:
            previous_path = self._last_icc_path_by_output.pop(state.info.name, "")
            self._remove_old_profile(previous_path, "")
            return True, ""

        try:
            self._run_colormgr(["device-make-profile-default", device_path, baseline_profile])
            verified, verify_error = self._verify_colord_profile(device_path, baseline_profile)
            if not verified:
                return False, verify_error
            previous_path = self._last_icc_path_by_output.pop(state.info.name, "")
            self._remove_old_profile(previous_path, "")
            return True, ""
        except FileNotFoundError:
            return False, "colormgr not found for colord fallback backend"
        except subprocess.CalledProcessError as exc:
            stderr = (exc.stderr or "").strip()
            return False, stderr or "Failed to restore default ICC profile through colormgr"
        except Exception as exc:
            return False, f"Failed to clear colord fallback profile: {exc}"

    def _run_kscreen(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["kscreen-doctor", *args],
            check=True,
            capture_output=True,
            text=True,
            timeout=KSCREEN_TIMEOUT_SECONDS,
        )

    def _run_colormgr(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["colormgr", *args],
            check=True,
            capture_output=True,
            text=True,
            timeout=COLORMGR_TIMEOUT_SECONDS,
        )

    def _run_ddcutil(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["ddcutil", *args],
            check=True,
            capture_output=True,
            text=True,
            timeout=DDCUTIL_TIMEOUT_SECONDS,
        )

    def _ensure_colord_profile_for_path(self, profile_path: str) -> tuple[str, str]:
        profile_ref, resolved_path = self._find_colord_profile_by_filename(profile_path)
        if profile_ref:
            return profile_ref, resolved_path

        try:
            self._run_colormgr(["import-profile", profile_path])
        except subprocess.CalledProcessError as exc:
            combined = f"{exc.stdout or ''}\n{exc.stderr or ''}".lower()
            if "already" not in combined:
                raise

        profile_ref, resolved_path = self._find_colord_profile_by_filename(profile_path)
        if profile_ref:
            return profile_ref, resolved_path
        profile_ref, resolved_path = self._find_colord_profile_by_basename(Path(profile_path).name)
        if profile_ref:
            return profile_ref, resolved_path

        source = Path(profile_path)
        alternate = source.with_name(f"{source.stem}-{int(time.time() * 1000)}{source.suffix}")
        shutil.copyfile(source, alternate)

        try:
            self._run_colormgr(["import-profile", str(alternate)])
        except subprocess.CalledProcessError as exc:
            combined = f"{exc.stdout or ''}\n{exc.stderr or ''}".lower()
            if "already" not in combined:
                raise

        profile_ref, resolved_path = self._find_colord_profile_by_filename(str(alternate))
        if profile_ref:
            return profile_ref, resolved_path
        profile_ref, resolved_path = self._find_colord_profile_by_basename(alternate.name)
        if profile_ref:
            return profile_ref, resolved_path
        raise RuntimeError(f"Unable to find imported colord profile for {profile_path}")

    def _find_colord_profile_by_filename(self, profile_path: str) -> tuple[str, str]:
        try:
            result = self._run_colormgr(["find-profile-by-filename", profile_path])
            blocks = self._parse_colormgr_blocks(result.stdout)
            if not blocks:
                return "", ""
            object_path = str(blocks[0].get("Object Path", "")).strip()
            filename = str(blocks[0].get("Filename", "")).strip()
            return object_path, filename
        except Exception:
            return "", ""

    def _find_colord_profile_by_basename(self, filename: str) -> tuple[str, str]:
        if not filename:
            return "", ""
        try:
            result = subprocess.run(
                ["colormgr", "get-profiles"],
                check=False,
                capture_output=True,
                text=True,
                timeout=COLORMGR_TIMEOUT_SECONDS,
            )
            blocks = self._parse_colormgr_blocks(result.stdout)
            for block in blocks:
                candidate_path = str(block.get("Filename", "")).strip()
                object_path = str(block.get("Object Path", "")).strip()
                if object_path and candidate_path and Path(candidate_path).name == filename:
                    return object_path, candidate_path
        except Exception:
            pass
        return "", ""

    def _get_colord_default_profile(self, device_path: str) -> tuple[str, str]:
        try:
            result = self._run_colormgr(["device-get-default-profile", device_path])
            blocks = self._parse_colormgr_blocks(result.stdout)
            if not blocks:
                return "", ""
            block = blocks[0]
            profile_ref = str(block.get("Object Path", "")).strip()
            filename = str(block.get("Filename", "")).strip()
            return profile_ref, filename
        except Exception:
            return "", ""

    def _verify_colord_profile(self, device_path: str, expected_profile_ref: str) -> tuple[bool, str]:
        profile_ref, current_path = self._get_colord_default_profile(device_path)
        if not profile_ref:
            return False, "Verification failed: default profile is not available for colord device"
        if not expected_profile_ref:
            return True, ""
        if profile_ref == expected_profile_ref:
            return True, ""
        return (
            False,
            (
                "Verification failed after apply: expected default profile "
                f"'{expected_profile_ref}' but colord reports '{profile_ref}' ({current_path})"
            ),
        )

    def _verify_icc_path(self, output_name: str, expected_path: str) -> tuple[bool, str]:
        try:
            result = self._run_kscreen(["-j"])
            payload = json.loads(result.stdout)
            for output in payload.get("outputs", []):
                if output.get("name") == output_name:
                    current = str(output.get("iccProfilePath", ""))
                    try:
                        brightness_raw = float(output.get("brightness", 1.0))
                    except (TypeError, ValueError):
                        brightness_raw = 1.0
                    self._reported_brightness_by_output[output_name] = int(
                        round(max(0.0, min(1.0, brightness_raw)) * 100.0)
                    )
                    if current == expected_path:
                        return True, ""
                    return False, (
                        f"Verification failed after apply: expected ICC path '{expected_path}' "
                        f"but compositor reports '{current}'"
                    )
            return False, f"Verification failed: output {output_name} not found in KScreen"
        except Exception as exc:
            return False, f"Verification failed: could not query KScreen state ({exc})"

    def set_brightness(self, output_name: str, brightness: int) -> tuple[bool, str]:
        state = self._find_output(output_name)
        if state is None:
            return False, f"Unknown output: {output_name}"

        brightness = max(0, min(100, int(brightness)))
        self._last_requested_brightness_by_output[output_name] = brightness

        if state.info.backend == "mutter":
            self._refresh_mutter_backlight_state()
            serial = self._mutter_backlight_serial
            limits = self._mutter_backlight_range_by_output.get(output_name)
            if serial is None or limits is None:
                return False, "Mutter backlight control unavailable for output"

            min_level, max_level = limits
            target = int(round(min_level + ((brightness / 100.0) * (max_level - min_level))))
            target = max(min_level, min(max_level, target))

            try:
                reply = self._call_mutter("SetBacklight", "usi", [int(serial), output_name, target])
                if reply.message_type != MessageType.METHOD_RETURN:
                    return False, "Failed to set brightness via Mutter DisplayConfig"
                self._refresh_mutter_backlight_state()
                reported = self._reported_brightness_by_output.get(output_name, brightness)
                if abs(reported - brightness) <= 2:
                    return True, ""
                return (
                    False,
                    f"Brightness verification failed: expected {brightness} but got {reported}",
                )
            except Exception as exc:
                return False, f"Failed to set brightness through Mutter DisplayConfig: {exc}"

        if state.info.backend == "ddc":
            display_id = self._ddc_display_by_output.get(output_name)
            brightness_max = self._ddc_brightness_max_by_output.get(output_name)
            if display_id is None:
                return False, "ddcutil brightness control unavailable for output"
            if brightness_max is None or brightness_max <= 0:
                self._reported_brightness_by_output[output_name] = brightness
                return True, ""

            target = int(round((brightness / 100.0) * float(brightness_max)))
            target = max(0, min(brightness_max, target))
            try:
                self._ddc_set_vcp_values(display_id, [(DDC_VCP_BRIGHTNESS, target)])
                verify = self._ddc_get_vcp_values(display_id, [DDC_VCP_BRIGHTNESS]).get(DDC_VCP_BRIGHTNESS)
                if verify is None:
                    self._reported_brightness_by_output[output_name] = brightness
                    return True, ""
                current_value, current_max = verify
                if current_max > 0:
                    reported = int(round((current_value / float(current_max)) * 100.0))
                else:
                    reported = brightness
                reported = max(0, min(100, reported))
                self._reported_brightness_by_output[output_name] = reported
                if abs(reported - brightness) <= 2:
                    return True, ""
                return False, f"Brightness verification failed: expected {brightness} but got {reported}"
            except FileNotFoundError:
                return False, "ddcutil not found for brightness control"
            except subprocess.CalledProcessError as exc:
                stderr = (exc.stderr or "").strip()
                return False, stderr or "Failed to set brightness through ddcutil"
            except Exception as exc:
                return False, f"Failed to set brightness through ddcutil: {exc}"

        if state.info.backend == "colord":
            self._reported_brightness_by_output[output_name] = brightness
            return True, ""

        if output_name not in self._kscreen_outputs:
            return False, "KScreen output mapping unavailable for brightness control"

        try:
            self._run_kscreen([f"output.{output_name}.brightness.{brightness}"])
            verified, message = self._verify_brightness(output_name, brightness)
            if verified:
                return True, ""
            return False, message
        except FileNotFoundError:
            return False, "kscreen-doctor not found for brightness control"
        except subprocess.CalledProcessError as exc:
            stderr = (exc.stderr or "").strip()
            return False, stderr or "Failed to set brightness through kscreen-doctor"
        except Exception as exc:
            return False, f"Failed to set brightness: {exc}"

    def _verify_brightness(self, output_name: str, expected_brightness: int) -> tuple[bool, str]:
        try:
            result = self._run_kscreen(["-j"])
            payload = json.loads(result.stdout)
            for output in payload.get("outputs", []):
                if output.get("name") != output_name:
                    continue
                try:
                    brightness_raw = float(output.get("brightness", 1.0))
                except (TypeError, ValueError):
                    brightness_raw = 1.0
                reported = int(round(max(0.0, min(1.0, brightness_raw)) * 100.0))
                self._reported_brightness_by_output[output_name] = reported
                if abs(reported - expected_brightness) <= 1:
                    return True, ""
                return (
                    False,
                    f"Brightness verification failed: expected {expected_brightness} but got {reported}",
                )
            return False, f"Brightness verification failed: output {output_name} not found"
        except Exception as exc:
            return False, f"Brightness verification failed: {exc}"

    def _write_icc_profile(self, output_name: str, values: RGBValues) -> str:
        profile_dir = Path.home() / ".config" / "linux-rgb-monitor" / "icc"
        profile_dir.mkdir(parents=True, exist_ok=True)
        profile_path = self._icc_profile_path(output_name, values)
        profile_path.write_bytes(self._build_icc_profile(values))
        return str(profile_path)

    @staticmethod
    def _icc_profile_path(output_name: str, values: RGBValues) -> Path:
        profile_dir = Path.home() / ".config" / "linux-rgb-monitor" / "icc"
        safe_name = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in output_name)
        desired = WaylandGammaController._derive_display_scales(values)
        red, green, blue = WaylandGammaController._derive_effective_scales(desired)
        red = int(round(red * 1000.0))
        green = int(round(green * 1000.0))
        blue = int(round(blue * 1000.0))
        return profile_dir / f"{safe_name}-r{red}-g{green}-b{blue}.icc"

    def _build_icc_profile(self, values: RGBValues) -> bytes:
        values = values.clamp()

        desired_red, desired_green, desired_blue = self._derive_display_scales(values)
        red_scale, green_scale, blue_scale = self._derive_effective_scales(
            (desired_red, desired_green, desired_blue)
        )

        def s15f16(number: float) -> int:
            return int(round(number * 65536.0))

        def u32(number: int) -> bytes:
            return struct.pack(">I", number & 0xFFFFFFFF)

        def u16(number: int) -> bytes:
            return struct.pack(">H", number & 0xFFFF)

        def xyz_tag(x: float, y: float, z: float) -> bytes:
            return b"XYZ " + (b"\x00" * 4) + struct.pack(">iii", s15f16(x), s15f16(y), s15f16(z))

        def curve_tag(gamma: float = 2.2) -> bytes:
            count = 256
            data = bytearray()
            data.extend(b"curv")
            data.extend(b"\x00" * 4)
            data.extend(u32(count))
            for index in range(count):
                base = index / 255.0
                shaped = max(0.0, min(1.0, base ** gamma))
                value = int(round(max(0.0, min(1.0, shaped)) * 65535.0))
                data.extend(u16(value))
            return bytes(data)

        def vcgt_tag(scales: tuple[float, float, float]) -> bytes:
            count = 256
            data = bytearray()
            data.extend(b"vcgt")
            data.extend(b"\x00" * 4)
            data.extend(u32(0))
            data.extend(u16(3))
            data.extend(u16(count))
            data.extend(u16(2))
            for channel_scale in scales:
                for index in range(count):
                    base = index / 255.0
                    shaped = min(1.0, base * channel_scale)
                    value = int(round(max(0.0, min(1.0, shaped)) * 65535.0))
                    data.extend(u16(value))
            return bytes(data)

        tags: dict[bytes, bytes] = {
            b"rXYZ": xyz_tag(0.4361, 0.2225, 0.0139),
            b"gXYZ": xyz_tag(0.3851, 0.7169, 0.0971),
            b"bXYZ": xyz_tag(0.1431, 0.0606, 0.7141),
            b"wtpt": xyz_tag(0.9642, 1.0, 0.8249),
            b"rTRC": curve_tag(),
            b"gTRC": curve_tag(),
            b"bTRC": curve_tag(),
            b"vcgt": vcgt_tag((red_scale, green_scale, blue_scale)),
        }

        order = [b"rXYZ", b"gXYZ", b"bXYZ", b"wtpt", b"rTRC", b"gTRC", b"bTRC", b"vcgt"]
        tag_count = len(order)

        header = bytearray(128)
        header[4:8] = b"pyRG"
        header[8:12] = struct.pack(">I", 0x02100000)
        header[12:16] = b"mntr"
        header[16:20] = b"RGB "
        header[20:24] = b"XYZ "
        header[36:40] = b"acsp"
        header[64:68] = b"\x00\x00\x00\x00"
        header[68:80] = struct.pack(">iii", s15f16(0.9642), s15f16(1.0), s15f16(0.8249))
        header[80:84] = b"pyRG"

        offset = 128 + 4 + tag_count * 12
        tag_entries: list[tuple[bytes, int, int]] = []
        data = bytearray()

        for signature in order:
            blob = tags[signature]
            tag_entries.append((signature, offset, len(blob)))
            data.extend(blob)
            pad = (4 - (len(data) % 4)) % 4
            if pad:
                data.extend(b"\x00" * pad)
            offset = 128 + 4 + tag_count * 12 + len(data)

        table = bytearray()
        table.extend(u32(tag_count))
        for signature, tag_offset, tag_size in tag_entries:
            table.extend(signature)
            table.extend(u32(tag_offset))
            table.extend(u32(tag_size))

        payload = bytes(header) + bytes(table) + bytes(data)
        total_size = len(payload)
        payload = struct.pack(">I", total_size) + payload[4:]
        return payload

    @staticmethod
    def _is_neutral(values: RGBValues) -> bool:
        return (
            abs(values.red - 1.0) < 0.0005
            and abs(values.green - 1.0) < 0.0005
            and abs(values.blue - 1.0) < 0.0005
        )

    @staticmethod
    def _derive_display_scales(values: RGBValues) -> tuple[float, float, float]:
        red = max(0.0, min(1.0, float(values.red)))
        green = max(0.0, min(1.0, float(values.green)))
        blue = max(0.0, min(1.0, float(values.blue)))
        return (red, green, blue)

    @staticmethod
    def _derive_effective_scales(desired_scales: tuple[float, float, float]) -> tuple[float, float, float]:
        red = max(0.0, min(1.0, float(desired_scales[0])))
        green = max(0.0, min(1.0, float(desired_scales[1])))
        blue = max(0.0, min(1.0, float(desired_scales[2])))

        luma = (LUMA_WEIGHTS[0] * red) + (LUMA_WEIGHTS[1] * green) + (LUMA_WEIGHTS[2] * blue)
        if luma <= 0.0001:
            return (red, green, blue)

        compensation = 1.0 / luma
        compensated_red = min(1.0, red * compensation)
        compensated_green = min(1.0, green * compensation)
        compensated_blue = min(1.0, blue * compensation)
        return (compensated_red, compensated_green, compensated_blue)

    def get_debug_snapshot(self, output_name: str, values: RGBValues) -> dict[str, str]:
        state = self._find_output(output_name)
        if state is None:
            return {
                "output": output_name,
                "error": "Output not found",
            }

        values = RGBValues(values.red, values.green, values.blue).clamp()
        desired_scales = self._derive_display_scales(values)
        scales = self._derive_effective_scales(desired_scales)
        desired_luma = (LUMA_WEIGHTS[0] * desired_scales[0]) + (LUMA_WEIGHTS[1] * desired_scales[1]) + (LUMA_WEIGHTS[2] * desired_scales[2])
        relative_luma = (LUMA_WEIGHTS[0] * scales[0]) + (LUMA_WEIGHTS[1] * scales[1]) + (LUMA_WEIGHTS[2] * scales[2])
        spread = max(scales) - min(scales)
        compensation = 1.0 if desired_luma <= 0.0001 else (relative_luma / desired_luma)
        neutral = self._is_neutral(values)
        expected_path = ""
        if state.info.backend in {"icc", "colord"} and not neutral:
            expected_path = str(self._icc_profile_path(output_name, values))

        requested_brightness = self._last_requested_brightness_by_output.get(
            output_name,
            self._reported_brightness_by_output.get(output_name, 100),
        )
        reported_brightness = self._reported_brightness_by_output.get(output_name, 100)

        return {
            "output": output_name,
            "backend": state.info.backend or "none",
            "supported": str(state.info.supported),
            "gamma_size": str(state.info.gamma_size),
            "conflict": state.info.conflict or "none",
            "requested_rgb": f"R {values.red:.3f}, G {values.green:.3f}, B {values.blue:.3f}",
            "derived_scales": f"R {desired_scales[0]:.3f}, G {desired_scales[1]:.3f}, B {desired_scales[2]:.3f}",
            "profile_scales": f"R {scales[0]:.3f}, G {scales[1]:.3f}, B {scales[2]:.3f}",
            "relative_brightness": f"{relative_luma * 100.0:.1f}%",
            "requested_relative_brightness": f"{desired_luma * 100.0:.1f}%",
            "luma_compensation": f"x{compensation:.3f}",
            "color_spread": f"{spread * 100.0:.1f}%",
            "requested_brightness": f"{requested_brightness}%",
            "reported_brightness": f"{reported_brightness}%",
            "tone_curve": "identity",
            "contrast_model": "unity (no extra contrast curve)",
            "black_point": "0.0% lift",
            "neutral": str(neutral),
            "expected_icc_path": expected_path or "<cleared>",
            "last_applied_icc_path": self._last_icc_path_by_output.get(output_name, "<cleared>"),
        }

    def _remove_old_profile(self, previous_path: str, current_path: str) -> None:
        if not previous_path or previous_path == current_path:
            return
        try:
            path = Path(previous_path)
            if path.exists() and path.is_file():
                path.unlink()
        except Exception:
            pass

    def shutdown(self) -> None:
        for state in self._outputs.values():
            try:
                if state.gamma_proxy is not None:
                    state.gamma_proxy.destroy()
            except Exception:
                pass
            try:
                if hasattr(state.output_proxy, "release"):
                    state.output_proxy.release()
            except Exception:
                pass

        if self._gamma_manager is not None:
            try:
                self._gamma_manager.destroy()
            except Exception:
                pass
            self._gamma_manager = None

        if self._display is not None:
            try:
                self._display.disconnect()
            except Exception:
                pass
            self._display = None

        if self._mutter_bus is not None:
            try:
                self._mutter_bus.disconnect()
            except Exception:
                pass
            self._mutter_bus = None
