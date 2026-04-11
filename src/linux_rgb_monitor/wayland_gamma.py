from __future__ import annotations

import json
import os
import struct
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from dbus_next import Message, MessageType
from dbus_next.glib import MessageBus
from pywayland.client import Display
from pywayland.protocol.wayland import WlOutput, WlRegistry

from .models import OutputInfo, RGBValues
from .protocols import ZwlrGammaControlManagerV1


KSCREEN_TIMEOUT_SECONDS = 8
LUMA_WEIGHTS = (0.2126, 0.7152, 0.0722)
SATURATION_CURVE_STRENGTH = 1.25
MUTTER_SERVICE = "org.gnome.Mutter.DisplayConfig"
MUTTER_PATH = "/org/gnome/Mutter/DisplayConfig"
MUTTER_IFACE = "org.gnome.Mutter.DisplayConfig"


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
        self._last_icc_path_by_output: dict[str, str] = {}
        self._mutter_crtc_by_output: dict[str, int] = {}
        self._mutter_gamma_size_by_output: dict[str, int] = {}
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
        self._mutter_crtc_by_output = {}
        self._mutter_gamma_size_by_output = {}

        if prefer_kde_fallback:
            self._kscreen_outputs = self._load_kscreen_output_map()
        elif prefer_gnome_fallback:
            self._load_mutter_output_map()
        else:
            self._load_mutter_output_map()
            if not self._mutter_crtc_by_output:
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
                kde_fallback_count = 0

                if prefer_gnome_fallback:
                    if not self._mutter_crtc_by_output:
                        self._load_mutter_output_map()
                    if self._mutter_crtc_by_output:
                        mutter_fallback_count = self._enable_mutter_fallback_for_outputs()
                    if mutter_fallback_count == 0:
                        if not self._kscreen_outputs:
                            self._kscreen_outputs = self._load_kscreen_output_map()
                        if self._kscreen_outputs:
                            kde_fallback_count = self._enable_icc_fallback_for_outputs()
                elif prefer_kde_fallback:
                    if self._kscreen_outputs:
                        kde_fallback_count = self._enable_icc_fallback_for_outputs()
                    if kde_fallback_count == 0:
                        self._load_mutter_output_map()
                        if self._mutter_crtc_by_output:
                            mutter_fallback_count = self._enable_mutter_fallback_for_outputs()
                else:
                    self._load_mutter_output_map()
                    if self._mutter_crtc_by_output:
                        mutter_fallback_count = self._enable_mutter_fallback_for_outputs()
                    if mutter_fallback_count == 0 and self._kscreen_outputs:
                        kde_fallback_count = self._enable_icc_fallback_for_outputs()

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
                else:
                    self.error_message = (
                        "Compositor does not expose zwlr_gamma_control_manager_v1 and no fallback backend "
                        "could be enabled (KScreen and Mutter fallback unavailable)."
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

        if state.gamma_proxy is None:
            return False, "Gamma control unavailable for output"
        if state.info.gamma_size <= 0:
            return False, "Output gamma size not available"
        if state.info.conflict:
            return False, state.info.conflict

        scales = self._derive_effective_scales(self._derive_display_scales(values), values.saturation)
        fd = self._create_gamma_fd(state.info.gamma_size, scales, values.saturation, values.contrast, values.gamma)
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

    def reset_output(self, output_name: str) -> tuple[bool, str]:
        state = self._find_output(output_name)
        if state is None:
            return False, f"Unknown output: {output_name}"
        if state.info.backend == "icc":
            return self._clear_icc_profile(state)
        if state.info.backend == "mutter":
            return self._reset_mutter_gamma(state)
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

    def _create_gamma_fd(
        self, size: int, scales: tuple[float, float, float], saturation: float, contrast: float, gamma: float
    ) -> int:
        if size <= 0:
            raise ValueError("Gamma size must be > 0")

        with tempfile.TemporaryFile() as temp:
            table = self._build_gamma_table(size, scales, saturation, contrast, gamma)
            temp.write(table)
            temp.flush()
            return os.dup(temp.fileno())

    @staticmethod
    def _build_gamma_table(
        size: int, scales: tuple[float, float, float], saturation: float, contrast: float, gamma: float
    ) -> bytes:
        if size == 1:
            base = [1.0]
        else:
            base = [index / (size - 1) for index in range(size)]

        def scale_channel(multiplier: float) -> bytes:
            m = max(0.0, min(1.0, float(multiplier)))
            tone_values = [WaylandGammaController._apply_tone_curve(v, saturation, contrast, gamma) for v in base]
            return b"".join(
                struct.pack(
                    "<H",
                    max(
                        0,
                        min(
                            65535,
                            int(round(value * 65535.0 * m)),
                        ),
                    ),
                )
                for value in tone_values
            )

        return scale_channel(scales[0]) + scale_channel(scales[1]) + scale_channel(scales[2])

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

            return loaded
        except Exception:
            return 0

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
    def _gamma_curve_values(
        size: int, multiplier: float, saturation: float, contrast: float, gamma: float
    ) -> list[int]:
        if size <= 0:
            return []
        if size == 1:
            base = [1.0]
        else:
            base = [index / (size - 1) for index in range(size)]
        m = max(0.0, min(1.0, float(multiplier)))
        return [
            max(
                0,
                min(
                    65535,
                    int(
                        round(
                            WaylandGammaController._apply_tone_curve(value, saturation, contrast, gamma) * 65535.0 * m
                        )
                    ),
                ),
            )
            for value in base
        ]

    def _apply_via_mutter(self, state: _OutputState, values: RGBValues) -> tuple[bool, str]:
        output_name = state.info.name
        crtc = self._mutter_crtc_by_output.get(output_name)
        gamma_size = self._mutter_gamma_size_by_output.get(output_name, 0)
        if crtc is None or gamma_size <= 0:
            return False, "Mutter CRTC mapping unavailable"

        values = values.clamp()
        scales = self._derive_effective_scales(self._derive_display_scales(values), values.saturation)
        red = self._gamma_curve_values(gamma_size, scales[0], values.saturation, values.contrast, values.gamma)
        green = self._gamma_curve_values(gamma_size, scales[1], values.saturation, values.contrast, values.gamma)
        blue = self._gamma_curve_values(gamma_size, scales[2], values.saturation, values.contrast, values.gamma)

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

    def _reset_mutter_gamma(self, state: _OutputState) -> tuple[bool, str]:
        return self._apply_via_mutter(state, RGBValues())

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

    def _run_kscreen(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["kscreen-doctor", *args],
            check=True,
            capture_output=True,
            text=True,
            timeout=KSCREEN_TIMEOUT_SECONDS,
        )

    def _verify_icc_path(self, output_name: str, expected_path: str) -> tuple[bool, str]:
        try:
            result = self._run_kscreen(["-j"])
            payload = json.loads(result.stdout)
            for output in payload.get("outputs", []):
                if output.get("name") == output_name:
                    current = str(output.get("iccProfilePath", ""))
                    if current == expected_path:
                        return True, ""
                    return False, (
                        f"Verification failed after apply: expected ICC path '{expected_path}' "
                        f"but compositor reports '{current}'"
                    )
            return False, f"Verification failed: output {output_name} not found in KScreen"
        except Exception as exc:
            return False, f"Verification failed: could not query KScreen state ({exc})"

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
        red, green, blue = WaylandGammaController._derive_effective_scales(desired, values.saturation)
        red = int(round(red * 1000.0))
        green = int(round(green * 1000.0))
        blue = int(round(blue * 1000.0))
        saturation = int(round(max(0.0, min(2.0, float(values.saturation))) * 1000.0))
        contrast = int(round(max(0.5, min(2.0, float(values.contrast))) * 1000.0))
        gamma = int(round(max(0.5, min(2.5, float(values.gamma))) * 1000.0))
        return profile_dir / f"{safe_name}-r{red}-g{green}-b{blue}-s{saturation}-c{contrast}-gm{gamma}.icc"

    def _build_icc_profile(self, values: RGBValues) -> bytes:
        values = values.clamp()

        desired_red, desired_green, desired_blue = self._derive_display_scales(values)
        red_scale, green_scale, blue_scale = self._derive_effective_scales(
            (desired_red, desired_green, desired_blue), values.saturation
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
                    shaped = min(
                        1.0,
                        self._apply_tone_curve(base, values.saturation, values.contrast, values.gamma) * channel_scale,
                    )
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
        values = values.clamp()
        return (
            abs(values.red - 1.0) < 0.0005
            and abs(values.green - 1.0) < 0.0005
            and abs(values.blue - 1.0) < 0.0005
            and abs(values.saturation - 1.0) < 0.0005
            and abs(values.contrast - 1.0) < 0.0005
            and abs(values.gamma - 1.0) < 0.0005
        )

    @staticmethod
    def _apply_saturation_curve(value: float, saturation: float) -> float:
        x = max(0.0, min(1.0, float(value)))
        sat = max(0.0, min(2.0, float(saturation)))
        sat_adj = max(0.0, min(2.5, sat**SATURATION_CURVE_STRENGTH))
        distance = (x - 0.5) * 2.0
        if abs(distance) < 1e-9:
            return 0.5
        exponent = 2.0 ** ((1.0 - sat_adj) * 2.0)
        mapped = (abs(distance) ** exponent) * (1.0 if distance >= 0.0 else -1.0)
        return max(0.0, min(1.0, 0.5 + (mapped * 0.5)))

    @staticmethod
    def _apply_gamma_curve(value: float, gamma: float) -> float:
        x = max(0.0, min(1.0, float(value)))
        g = max(0.5, min(2.5, float(gamma)))
        exponent = 1.0 / g
        return max(0.0, min(1.0, x**exponent))

    @staticmethod
    def _apply_contrast_curve(value: float, contrast: float) -> float:
        x = max(0.0, min(1.0, float(value)))
        c = max(0.5, min(2.0, float(contrast)))
        return max(0.0, min(1.0, 0.5 + ((x - 0.5) * c)))

    @staticmethod
    def _apply_tone_curve(value: float, saturation: float, contrast: float, gamma: float) -> float:
        x = WaylandGammaController._apply_saturation_curve(value, saturation)
        x = WaylandGammaController._apply_gamma_curve(x, gamma)
        return WaylandGammaController._apply_contrast_curve(x, contrast)

    @staticmethod
    def _derive_display_scales(values: RGBValues) -> tuple[float, float, float]:
        red = max(0.0, min(1.0, float(values.red)))
        green = max(0.0, min(1.0, float(values.green)))
        blue = max(0.0, min(1.0, float(values.blue)))
        return (red, green, blue)

    @staticmethod
    def _derive_effective_scales(
        desired_scales: tuple[float, float, float], saturation: float = 1.0
    ) -> tuple[float, float, float]:
        red = max(0.0, min(1.0, float(desired_scales[0])))
        green = max(0.0, min(1.0, float(desired_scales[1])))
        blue = max(0.0, min(1.0, float(desired_scales[2])))
        sat = max(0.0, min(2.0, float(saturation)))
        sat_adj = sat**SATURATION_CURVE_STRENGTH
        luma = (LUMA_WEIGHTS[0] * red) + (LUMA_WEIGHTS[1] * green) + (LUMA_WEIGHTS[2] * blue)
        mixed_red = max(0.0, min(1.0, luma + (sat_adj * (red - luma))))
        mixed_green = max(0.0, min(1.0, luma + (sat_adj * (green - luma))))
        mixed_blue = max(0.0, min(1.0, luma + (sat_adj * (blue - luma))))
        return (mixed_red, mixed_green, mixed_blue)

    def get_debug_snapshot(self, output_name: str, values: RGBValues) -> dict[str, str]:
        state = self._find_output(output_name)
        if state is None:
            return {
                "output": output_name,
                "error": "Output not found",
            }

        values = RGBValues(values.red, values.green, values.blue, values.saturation, values.contrast, values.gamma).clamp()
        desired_scales = self._derive_display_scales(values)
        scales = self._derive_effective_scales(desired_scales, values.saturation)
        desired_luma = (LUMA_WEIGHTS[0] * desired_scales[0]) + (LUMA_WEIGHTS[1] * desired_scales[1]) + (LUMA_WEIGHTS[2] * desired_scales[2])
        relative_luma = (LUMA_WEIGHTS[0] * scales[0]) + (LUMA_WEIGHTS[1] * scales[1]) + (LUMA_WEIGHTS[2] * scales[2])
        spread = max(scales) - min(scales)
        compensation = 1.0 if desired_luma <= 0.0001 else (relative_luma / desired_luma)
        neutral = self._is_neutral(values)
        expected_path = ""
        if state.info.backend == "icc" and not neutral:
            expected_path = str(self._icc_profile_path(output_name, values))

        return {
            "output": output_name,
            "backend": state.info.backend or "none",
            "supported": str(state.info.supported),
            "gamma_size": str(state.info.gamma_size),
            "conflict": state.info.conflict or "none",
            "requested_rgb": f"R {values.red:.3f}, G {values.green:.3f}, B {values.blue:.3f}",
            "requested_saturation": f"{values.saturation * 100.0:.1f}%",
            "effective_saturation": f"{(max(0.0, min(2.0, values.saturation)) ** SATURATION_CURVE_STRENGTH) * 100.0:.1f}%",
            "requested_contrast": f"{values.contrast * 100.0:.1f}%",
            "requested_gamma": f"{values.gamma * 100.0:.1f}%",
            "derived_scales": f"R {desired_scales[0]:.3f}, G {desired_scales[1]:.3f}, B {desired_scales[2]:.3f}",
            "profile_scales": f"R {scales[0]:.3f}, G {scales[1]:.3f}, B {scales[2]:.3f}",
            "relative_brightness": f"{relative_luma * 100.0:.1f}%",
            "requested_relative_brightness": f"{desired_luma * 100.0:.1f}%",
            "luma_compensation": f"x{compensation:.3f}",
            "color_spread": f"{spread * 100.0:.1f}%",
            "tone_curve": "vcgt attenuation + saturation + gamma + contrast",
            "contrast_model": "midpoint linear contrast",
            "saturation_model": (
                "hybrid approximation: luma mix on channel scales + tone curve, "
                f"s_adj = sat^{SATURATION_CURVE_STRENGTH:.2f}"
            ),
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
