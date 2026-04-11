from __future__ import annotations

import signal

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gio", "2.0")

from gi.repository import Gio, GLib, Gtk

from .config_store import ConfigStore
from .models import RGBValues
from .nightlight_status import NightLightStatus
from .status_notifier import StatusNotifier
from .wayland_gamma import WaylandGammaController


APP_ID = "com.linuxrgbmonitor.App"
UI_MIN = -50.0
UI_MAX = 0.0
UI_STEP = 1.0
CHANNEL_REDUCTION_MAX = 1.0
SATURATION_UI_MIN = -100.0
SATURATION_UI_MAX = 100.0
SATURATION_UI_STEP = 1.0
CONTRAST_UI_MIN = -100.0
CONTRAST_UI_MAX = 100.0
CONTRAST_UI_STEP = 1.0
GAMMA_UI_MIN = -100.0
GAMMA_UI_MAX = 100.0
GAMMA_UI_STEP = 1.0


class RGBApplication(Gtk.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)
        self.window: Gtk.ApplicationWindow | None = None
        self.banner_label: Gtk.Label | None = None
        self.output_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.output_rows: dict[str, dict[str, dict[str, object]]] = {}
        self.output_debug_labels: dict[str, Gtk.Label] = {}

        self.config = ConfigStore()
        self.gamma = WaylandGammaController()
        self.nightlight = NightLightStatus()
        self.status_notifier = StatusNotifier(
            on_activate=self._on_tray_activate,
            on_secondary_activate=self._on_tray_secondary_activate,
            on_context_menu=self._on_tray_context_menu,
        )

        self._poll_id = 0
        self._debounce_id = 0
        self._syncing_controls = False

    @staticmethod
    def _multiplier_to_ui_value(multiplier: float) -> float:
        value = max(0.0, min(1.0, float(multiplier)))
        ui = -((1.0 - value) / CHANNEL_REDUCTION_MAX) * 100.0
        return max(UI_MIN, min(UI_MAX, round(ui)))

    @staticmethod
    def _ui_value_to_multiplier(ui_value: float) -> float:
        value = float(ui_value)
        multiplier = 1.0 - (((-value) / 100.0) * CHANNEL_REDUCTION_MAX)
        return max(0.0, min(1.0, multiplier))

    @staticmethod
    def _saturation_to_ui_value(saturation: float) -> float:
        value = max(0.0, min(2.0, float(saturation)))
        ui = (value - 1.0) * 100.0
        return max(SATURATION_UI_MIN, min(SATURATION_UI_MAX, round(ui)))

    @staticmethod
    def _ui_value_to_saturation(ui_value: float) -> float:
        value = float(ui_value)
        saturation = 1.0 + (value / 100.0)
        return max(0.0, min(2.0, saturation))

    @staticmethod
    def _factor_to_centered_ui(value: float, minimum: float, maximum: float) -> float:
        current = max(minimum, min(maximum, float(value)))
        if current >= 1.0:
            span = maximum - 1.0
            if span <= 0.0:
                return 0.0
            ui = ((current - 1.0) / span) * 100.0
        else:
            span = 1.0 - minimum
            if span <= 0.0:
                return 0.0
            ui = -((1.0 - current) / span) * 100.0
        return max(-100.0, min(100.0, round(ui)))

    @staticmethod
    def _centered_ui_to_factor(ui_value: float, minimum: float, maximum: float) -> float:
        value = max(-100.0, min(100.0, float(ui_value)))
        if value >= 0.0:
            factor = 1.0 + ((value / 100.0) * (maximum - 1.0))
        else:
            factor = 1.0 - (((-value) / 100.0) * (1.0 - minimum))
        return max(minimum, min(maximum, factor))

    @staticmethod
    def _contrast_to_ui_value(contrast: float) -> float:
        return RGBApplication._factor_to_centered_ui(contrast, 0.5, 2.0)

    @staticmethod
    def _ui_value_to_contrast(ui_value: float) -> float:
        return RGBApplication._centered_ui_to_factor(ui_value, 0.5, 2.0)

    @staticmethod
    def _gamma_to_ui_value(gamma: float) -> float:
        return RGBApplication._factor_to_centered_ui(gamma, 0.5, 2.5)

    @staticmethod
    def _ui_value_to_gamma(ui_value: float) -> float:
        return RGBApplication._centered_ui_to_factor(ui_value, 0.5, 2.5)

    def do_activate(self) -> None:
        if self.window is None:
            self.window = Gtk.ApplicationWindow(application=self)
            self.window.set_title("Linux RGB Monitor")
            self.window.set_default_size(920, 650)
            self.window.connect("close-request", self._on_close_request)
            self.window.set_child(self._build_ui())

        self._start_backends()
        self._rebuild_outputs_ui()
        self.window.present()

    def _build_ui(self) -> Gtk.Widget:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.set_margin_top(12)
        root.set_margin_bottom(12)
        root.set_margin_start(12)
        root.set_margin_end(12)

        self.banner_label = Gtk.Label(xalign=0)
        self.banner_label.set_wrap(True)
        self.banner_label.set_selectable(False)
        root.append(self.banner_label)

        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        root.append(controls)

        enabled_switch = Gtk.Switch(active=self.config.get_enabled())
        enabled_switch.connect("notify::active", self._on_enabled_toggled)
        enabled_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        enabled_row.append(Gtk.Label(label="Enabled", xalign=0))
        enabled_row.append(enabled_switch)
        controls.append(enabled_row)

        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_child(self.output_list)
        root.append(scroller)

        return root

    def _start_backends(self) -> None:
        self.gamma.connect()

        if self._poll_id == 0:
            self._poll_id = GLib.timeout_add(100, self._on_poll_wayland)

        if not self.status_notifier.available:
            self.status_notifier.start()

        self._update_banner()

    def _on_poll_wayland(self) -> bool:
        self.gamma.poll()
        return True

    def _update_banner(self) -> None:
        if self.banner_label is None:
            return

        messages: list[str] = []
        if self.gamma.error_message:
            messages.append(self.gamma.error_message)
        if self.nightlight.looks_active():
            messages.append("KDE Night Light appears active. It can conflict with RGB gamma control.")
        if self.status_notifier.error_message:
            messages.append(self.status_notifier.error_message)

        conflict_outputs = [info.name for info in self.gamma.list_outputs() if info.conflict]
        if conflict_outputs:
            messages.append("Conflicted outputs: " + ", ".join(conflict_outputs))

        if messages:
            self.banner_label.set_label(" | ".join(messages))
            self.banner_label.set_visible(True)
        else:
            self.banner_label.set_label("Ready")
            self.banner_label.set_visible(True)

    def _clear_box(self, box: Gtk.Box) -> None:
        child = box.get_first_child()
        while child is not None:
            next_child = child.get_next_sibling()
            box.remove(child)
            child = next_child

    def _rebuild_outputs_ui(self) -> None:
        self._clear_box(self.output_list)
        self.output_rows.clear()
        self.output_debug_labels.clear()

        outputs = self.gamma.list_outputs()
        if not outputs:
            self.output_list.append(Gtk.Label(label="No outputs found.", xalign=0))
            self._update_banner()
            return

        for output in outputs:
            output_key = output.name
            saved = self.config.get_output_values(output_key)

            frame = Gtk.Frame(label=output.name)
            frame_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            frame_box.set_margin_top(8)
            frame_box.set_margin_bottom(8)
            frame_box.set_margin_start(8)
            frame_box.set_margin_end(8)

            desc_parts = [part for part in [output.description, output.make, output.model] if part]
            desc = " - ".join(desc_parts) if desc_parts else "No output metadata"
            frame_box.append(Gtk.Label(label=desc, xalign=0))

            backend_text = {
                "gamma": "Backend: Wayland gamma",
                "mutter": "Backend: Mutter DisplayConfig fallback",
                "ddc": "Backend: ddcutil DDC/CI fallback",
                "icc": "Backend: KScreen ICC fallback",
                "colord": "Backend: colord ICC fallback",
            }.get(output.backend, "Backend: unavailable")
            frame_box.append(Gtk.Label(label=backend_text, xalign=0))

            if output.conflict:
                warning = Gtk.Label(label=f"Warning: {output.conflict}", xalign=0)
                warning.add_css_class("error")
                frame_box.append(warning)

            safety_warning = Gtk.Label(
                label=(
                    "Warning: Do not reduce all RGB sliders too far at once. "
                    "You may make the screen difficult to see."
                ),
                xalign=0,
            )
            safety_warning.set_wrap(True)
            frame_box.append(safety_warning)

            sliders: dict[str, dict[str, object]] = {}
            for channel, value in (("Red", saved.red), ("Green", saved.green), ("Blue", saved.blue)):
                channel_key = channel.lower()
                ui_value = self._multiplier_to_ui_value(value)

                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                row.append(Gtk.Label(label=channel, xalign=0))

                adjustment = Gtk.Adjustment(value=ui_value, lower=UI_MIN, upper=UI_MAX, step_increment=UI_STEP)
                spin = Gtk.SpinButton(adjustment=adjustment, climb_rate=1.0, digits=0)
                spin.set_numeric(True)
                spin.set_width_chars(7)
                spin.connect("value-changed", self._on_channel_spin_changed, output_key, channel_key)
                row.append(spin)

                scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, UI_MIN, UI_MAX, UI_STEP)
                scale.set_hexpand(True)
                scale.set_digits(0)
                scale.set_value(ui_value)
                scale.connect("value-changed", self._on_channel_scale_changed, output_key, channel_key)
                row.append(scale)
                frame_box.append(row)
                sliders[channel_key] = {"scale": scale, "spin": spin}

            saturation_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            saturation_row.append(Gtk.Label(label="Saturation", xalign=0))
            saturation_ui = self._saturation_to_ui_value(saved.saturation)
            saturation_adjustment = Gtk.Adjustment(
                value=saturation_ui,
                lower=SATURATION_UI_MIN,
                upper=SATURATION_UI_MAX,
                step_increment=SATURATION_UI_STEP,
            )
            saturation_spin = Gtk.SpinButton(adjustment=saturation_adjustment, climb_rate=1.0, digits=0)
            saturation_spin.set_numeric(True)
            saturation_spin.set_width_chars(7)
            saturation_spin.connect("value-changed", self._on_channel_spin_changed, output_key, "saturation")
            saturation_row.append(saturation_spin)

            saturation_scale = Gtk.Scale.new_with_range(
                Gtk.Orientation.HORIZONTAL,
                SATURATION_UI_MIN,
                SATURATION_UI_MAX,
                SATURATION_UI_STEP,
            )
            saturation_scale.set_hexpand(True)
            saturation_scale.set_digits(0)
            saturation_scale.set_value(saturation_ui)
            saturation_scale.connect("value-changed", self._on_channel_scale_changed, output_key, "saturation")
            saturation_row.append(saturation_scale)
            frame_box.append(saturation_row)
            sliders["saturation"] = {"scale": saturation_scale, "spin": saturation_spin}

            contrast_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            contrast_row.append(Gtk.Label(label="Contrast", xalign=0))
            contrast_ui = self._contrast_to_ui_value(saved.contrast)
            contrast_adjustment = Gtk.Adjustment(
                value=contrast_ui,
                lower=CONTRAST_UI_MIN,
                upper=CONTRAST_UI_MAX,
                step_increment=CONTRAST_UI_STEP,
            )
            contrast_spin = Gtk.SpinButton(adjustment=contrast_adjustment, climb_rate=1.0, digits=0)
            contrast_spin.set_numeric(True)
            contrast_spin.set_width_chars(7)
            contrast_spin.connect("value-changed", self._on_channel_spin_changed, output_key, "contrast")
            contrast_row.append(contrast_spin)

            contrast_scale = Gtk.Scale.new_with_range(
                Gtk.Orientation.HORIZONTAL,
                CONTRAST_UI_MIN,
                CONTRAST_UI_MAX,
                CONTRAST_UI_STEP,
            )
            contrast_scale.set_hexpand(True)
            contrast_scale.set_digits(0)
            contrast_scale.set_value(contrast_ui)
            contrast_scale.connect("value-changed", self._on_channel_scale_changed, output_key, "contrast")
            contrast_row.append(contrast_scale)
            frame_box.append(contrast_row)
            sliders["contrast"] = {"scale": contrast_scale, "spin": contrast_spin}

            gamma_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            gamma_row.append(Gtk.Label(label="Gamma", xalign=0))
            gamma_ui = self._gamma_to_ui_value(saved.gamma)
            gamma_adjustment = Gtk.Adjustment(
                value=gamma_ui,
                lower=GAMMA_UI_MIN,
                upper=GAMMA_UI_MAX,
                step_increment=GAMMA_UI_STEP,
            )
            gamma_spin = Gtk.SpinButton(adjustment=gamma_adjustment, climb_rate=1.0, digits=0)
            gamma_spin.set_numeric(True)
            gamma_spin.set_width_chars(7)
            gamma_spin.connect("value-changed", self._on_channel_spin_changed, output_key, "gamma")
            gamma_row.append(gamma_spin)

            gamma_scale = Gtk.Scale.new_with_range(
                Gtk.Orientation.HORIZONTAL,
                GAMMA_UI_MIN,
                GAMMA_UI_MAX,
                GAMMA_UI_STEP,
            )
            gamma_scale.set_hexpand(True)
            gamma_scale.set_digits(0)
            gamma_scale.set_value(gamma_ui)
            gamma_scale.connect("value-changed", self._on_channel_scale_changed, output_key, "gamma")
            gamma_row.append(gamma_scale)
            frame_box.append(gamma_row)
            sliders["gamma"] = {"scale": gamma_scale, "spin": gamma_spin}

            button_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            reset_btn = Gtk.Button(label="Reset")
            reset_btn.connect("clicked", self._on_reset_single_clicked, output_key)
            button_row.append(reset_btn)
            frame_box.append(button_row)

            debug_frame = Gtk.Expander(label="Debug")
            debug_frame.set_expanded(False)
            debug_label = Gtk.Label(xalign=0)
            debug_label.set_wrap(True)
            debug_label.set_selectable(True)
            debug_label.add_css_class("monospace")
            debug_frame.set_child(debug_label)
            frame_box.append(debug_frame)

            frame.set_child(frame_box)
            self.output_list.append(frame)
            self.output_rows[output_key] = sliders
            self.output_debug_labels[output_key] = debug_label
            self._update_output_debug(output_key)

        self._update_banner()

    def _collect_values(self, output_key: str) -> RGBValues:
        row = self.output_rows[output_key]
        return RGBValues(
            red=self._ui_value_to_multiplier(row["red"]["spin"].get_value()),
            green=self._ui_value_to_multiplier(row["green"]["spin"].get_value()),
            blue=self._ui_value_to_multiplier(row["blue"]["spin"].get_value()),
            saturation=self._ui_value_to_saturation(row["saturation"]["spin"].get_value()),
            contrast=self._ui_value_to_contrast(row["contrast"]["spin"].get_value()),
            gamma=self._ui_value_to_gamma(row["gamma"]["spin"].get_value()),
        ).clamp()

    def _all_values(self) -> dict[str, RGBValues]:
        return {key: self._collect_values(key) for key in self.output_rows}

    def _schedule_apply_all(self) -> None:
        if self._debounce_id != 0:
            GLib.source_remove(self._debounce_id)
        self._debounce_id = GLib.timeout_add(120, self._debounced_apply)

    def _cancel_debounce(self) -> None:
        if self._debounce_id != 0:
            GLib.source_remove(self._debounce_id)
            self._debounce_id = 0

    def _debounced_apply(self) -> bool:
        self._debounce_id = 0
        all_values = self._all_values()
        for output_key, values in all_values.items():
            self.config.set_output_values(output_key, values)

        if not self.config.get_enabled():
            return False

        errors = self.gamma.apply_all(all_values)
        for output_key in self.output_rows:
            self._update_output_debug(output_key)

        if errors:
            self._update_banner()
        return False

    def _on_channel_scale_changed(self, scale: Gtk.Scale, output_key: str, channel: str) -> None:
        _ = output_key
        if self._syncing_controls:
            return
        spin: Gtk.SpinButton = self.output_rows[output_key][channel]["spin"]  # type: ignore[assignment]
        value = scale.get_value()
        if abs(spin.get_value() - value) > 0.001:
            self._syncing_controls = True
            spin.set_value(value)
            self._syncing_controls = False
        self._schedule_apply_all()
        self._update_output_debug(output_key)

    def _on_channel_spin_changed(self, spin: Gtk.SpinButton, output_key: str, channel: str) -> None:
        _ = output_key
        if self._syncing_controls:
            return
        scale: Gtk.Scale = self.output_rows[output_key][channel]["scale"]  # type: ignore[assignment]
        value = spin.get_value()
        if abs(scale.get_value() - value) > 0.001:
            self._syncing_controls = True
            scale.set_value(value)
            self._syncing_controls = False
        self._schedule_apply_all()
        self._update_output_debug(output_key)

    def _set_output_ui_values(self, output_key: str, values: RGBValues) -> None:
        row = self.output_rows.get(output_key)
        if row is None:
            return
        self._syncing_controls = True
        try:
            for channel, multiplier in (("red", values.red), ("green", values.green), ("blue", values.blue)):
                ui_value = self._multiplier_to_ui_value(multiplier)
                scale: Gtk.Scale = row[channel]["scale"]  # type: ignore[assignment]
                spin: Gtk.SpinButton = row[channel]["spin"]  # type: ignore[assignment]
                scale.set_value(ui_value)
                spin.set_value(ui_value)
            saturation_ui = self._saturation_to_ui_value(values.saturation)
            saturation_scale: Gtk.Scale = row["saturation"]["scale"]  # type: ignore[assignment]
            saturation_spin: Gtk.SpinButton = row["saturation"]["spin"]  # type: ignore[assignment]
            saturation_scale.set_value(saturation_ui)
            saturation_spin.set_value(saturation_ui)
            contrast_ui = self._contrast_to_ui_value(values.contrast)
            contrast_scale: Gtk.Scale = row["contrast"]["scale"]  # type: ignore[assignment]
            contrast_spin: Gtk.SpinButton = row["contrast"]["spin"]  # type: ignore[assignment]
            contrast_scale.set_value(contrast_ui)
            contrast_spin.set_value(contrast_ui)
            gamma_ui = self._gamma_to_ui_value(values.gamma)
            gamma_scale: Gtk.Scale = row["gamma"]["scale"]  # type: ignore[assignment]
            gamma_spin: Gtk.SpinButton = row["gamma"]["spin"]  # type: ignore[assignment]
            gamma_scale.set_value(gamma_ui)
            gamma_spin.set_value(gamma_ui)
        finally:
            self._syncing_controls = False
        self._update_output_debug(output_key)

    def _update_output_debug(self, output_key: str) -> None:
        label = self.output_debug_labels.get(output_key)
        if label is None or output_key not in self.output_rows:
            return
        values = self._collect_values(output_key)
        snapshot = self.gamma.get_debug_snapshot(output_key, values)
        order = [
            "output",
            "backend",
            "supported",
            "gamma_size",
            "conflict",
            "requested_rgb",
            "requested_saturation",
            "effective_saturation",
            "requested_contrast",
            "requested_gamma",
            "derived_scales",
            "profile_scales",
            "relative_brightness",
            "requested_relative_brightness",
            "color_spread",
            "tone_curve",
            "contrast_model",
            "black_point",
            "neutral",
            "expected_icc_path",
            "last_applied_icc_path",
        ]
        lines: list[str] = []
        for key in order:
            if key in snapshot:
                lines.append(f"{key}: {snapshot[key]}")
        for key, value in snapshot.items():
            if key not in order:
                lines.append(f"{key}: {value}")
        label.set_label("\n".join(lines))

    def _on_reset_single_clicked(self, _button: Gtk.Button, output_key: str) -> None:
        self._cancel_debounce()
        self._set_output_ui_values(output_key, RGBValues())
        ok, message = self.gamma.reset_output(output_key)
        if not ok and message and self.banner_label is not None:
            self.banner_label.set_label(message)
        if self.gamma.backend_requires_neutral_profile(output_key):
            self.config.set_output_values(output_key, RGBValues())
        else:
            self.config.set_output_values(output_key, RGBValues(red=1.0, green=1.0, blue=1.0))
        self._update_output_debug(output_key)
        self._update_banner()

    def _on_enabled_toggled(self, switch: Gtk.Switch, _pspec: object) -> None:
        self._cancel_debounce()
        enabled = switch.get_active()
        self.config.set_enabled(enabled)
        self.status_notifier.set_active(enabled)
        if not enabled:
            self.gamma.reset_all()
        else:
            self.gamma.apply_all(self._all_values())
        for output_key in self.output_rows:
            self._update_output_debug(output_key)
        self._update_banner()

    def _on_tray_activate(self) -> None:
        if self.window is not None:
            self.window.present()

    def _on_tray_secondary_activate(self) -> None:
        enabled = not self.config.get_enabled()
        self.config.set_enabled(enabled)
        self.status_notifier.set_active(enabled)
        if enabled:
            self.gamma.apply_all(self._all_values())
        else:
            self.gamma.reset_all()
        for output_key in self.output_rows:
            self._update_output_debug(output_key)
        self._update_banner()

    def _on_tray_context_menu(self) -> None:
        if self.window is not None:
            self.window.present()

    def _on_close_request(self, _window: Gtk.ApplicationWindow) -> bool:
        self._shutdown()
        return False

    def do_shutdown(self) -> None:
        self._shutdown()
        Gtk.Application.do_shutdown(self)

    def _shutdown(self) -> None:
        self._cancel_debounce()
        if self._poll_id != 0:
            GLib.source_remove(self._poll_id)
            self._poll_id = 0
        self.gamma.shutdown()
        self.status_notifier.shutdown()


def main() -> int:
    app = RGBApplication()

    def _signal_handler(_sig: int, _frame: object) -> None:
        app.quit()

    signal.signal(signal.SIGINT, _signal_handler)
    signal.signal(signal.SIGTERM, _signal_handler)
    return app.run(None)
