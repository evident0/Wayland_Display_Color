from __future__ import annotations

import signal

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gio", "2.0")

from gi.repository import Gio, GLib, Gtk

from .autostart import set_autostart
from .config_store import ConfigStore
from .models import RGBValues
from .nightlight_status import NightLightStatus
from .status_notifier import StatusNotifier
from .wayland_gamma import WaylandGammaController


APP_ID = "com.linuxrgbmonitor.App"
UI_MIN = -100.0
UI_MAX = 0.0
UI_STEP = 1.0
CHANNEL_REDUCTION_MAX = 1.0
BRIGHTNESS_MIN = 0.0
BRIGHTNESS_MAX = 100.0
BRIGHTNESS_STEP = 1.0


class RGBApplication(Gtk.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)
        self.window: Gtk.ApplicationWindow | None = None
        self.banner_label: Gtk.Label | None = None
        self.output_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.output_rows: dict[str, dict[str, dict[str, object]]] = {}
        self.output_brightness_widgets: dict[str, dict[str, object]] = {}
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

        apply_all_btn = Gtk.Button(label="Apply All")
        apply_all_btn.connect("clicked", self._on_apply_all_clicked)
        controls.append(apply_all_btn)

        reset_all_btn = Gtk.Button(label="Reset All")
        reset_all_btn.connect("clicked", self._on_reset_all_clicked)
        controls.append(reset_all_btn)

        refresh_btn = Gtk.Button(label="Refresh Outputs")
        refresh_btn.connect("clicked", self._on_refresh_clicked)
        controls.append(refresh_btn)

        enabled_switch = Gtk.Switch(active=self.config.get_enabled())
        enabled_switch.connect("notify::active", self._on_enabled_toggled)
        enabled_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        enabled_row.append(Gtk.Label(label="Enabled", xalign=0))
        enabled_row.append(enabled_switch)
        controls.append(enabled_row)

        autostart_switch = Gtk.Switch(active=self.config.get_autostart())
        autostart_switch.connect("notify::active", self._on_autostart_toggled)
        autostart_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        autostart_row.append(Gtk.Label(label="Autostart", xalign=0))
        autostart_row.append(autostart_switch)
        controls.append(autostart_row)

        preset_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        root.append(preset_row)

        self.preset_combo = Gtk.ComboBoxText()
        self._reload_preset_combo()
        preset_row.append(self.preset_combo)

        apply_preset_btn = Gtk.Button(label="Apply Preset")
        apply_preset_btn.connect("clicked", self._on_apply_preset_clicked)
        preset_row.append(apply_preset_btn)

        save_preset_btn = Gtk.Button(label="Save Preset")
        save_preset_btn.connect("clicked", self._on_save_preset_clicked)
        preset_row.append(save_preset_btn)

        delete_preset_btn = Gtk.Button(label="Delete Preset")
        delete_preset_btn.connect("clicked", self._on_delete_preset_clicked)
        preset_row.append(delete_preset_btn)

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
        self.output_brightness_widgets.clear()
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

            brightness_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            brightness_row.append(Gtk.Label(label="Brightness", xalign=0))
            brightness_value = float(self.config.get_output_brightness(output_key))
            brightness_adj = Gtk.Adjustment(
                value=brightness_value,
                lower=BRIGHTNESS_MIN,
                upper=BRIGHTNESS_MAX,
                step_increment=BRIGHTNESS_STEP,
            )
            brightness_spin = Gtk.SpinButton(adjustment=brightness_adj, climb_rate=1.0, digits=0)
            brightness_spin.set_numeric(True)
            brightness_spin.set_width_chars(7)
            brightness_spin.connect("value-changed", self._on_brightness_spin_changed, output_key)
            brightness_row.append(brightness_spin)

            brightness_scale = Gtk.Scale.new_with_range(
                Gtk.Orientation.HORIZONTAL,
                BRIGHTNESS_MIN,
                BRIGHTNESS_MAX,
                BRIGHTNESS_STEP,
            )
            brightness_scale.set_hexpand(True)
            brightness_scale.set_digits(0)
            brightness_scale.set_value(brightness_value)
            brightness_scale.connect("value-changed", self._on_brightness_scale_changed, output_key)
            brightness_row.append(brightness_scale)
            frame_box.append(brightness_row)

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

            button_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            apply_btn = Gtk.Button(label="Apply")
            apply_btn.connect("clicked", self._on_apply_single_clicked, output_key)
            button_row.append(apply_btn)

            reset_btn = Gtk.Button(label="Reset")
            reset_btn.connect("clicked", self._on_reset_single_clicked, output_key)
            button_row.append(reset_btn)
            frame_box.append(button_row)

            debug_frame = Gtk.Frame(label="Debug")
            debug_label = Gtk.Label(xalign=0)
            debug_label.set_wrap(True)
            debug_label.set_selectable(True)
            debug_label.add_css_class("monospace")
            debug_frame.set_child(debug_label)
            frame_box.append(debug_frame)

            frame.set_child(frame_box)
            self.output_list.append(frame)
            self.output_rows[output_key] = sliders
            self.output_brightness_widgets[output_key] = {"scale": brightness_scale, "spin": brightness_spin}
            self.output_debug_labels[output_key] = debug_label

            if self.config.get_enabled():
                ok, message = self.gamma.set_brightness(output_key, int(brightness_value))
                if not ok and message and self.banner_label is not None:
                    self.banner_label.set_label(message)
            self._update_output_debug(output_key)

        self._update_banner()

    def _collect_values(self, output_key: str) -> RGBValues:
        row = self.output_rows[output_key]
        return RGBValues(
            red=self._ui_value_to_multiplier(row["red"]["spin"].get_value()),
            green=self._ui_value_to_multiplier(row["green"]["spin"].get_value()),
            blue=self._ui_value_to_multiplier(row["blue"]["spin"].get_value()),
        ).clamp()

    def _all_values(self) -> dict[str, RGBValues]:
        return {key: self._collect_values(key) for key in self.output_rows}

    def _collect_brightness(self, output_key: str) -> int:
        row = self.output_brightness_widgets.get(output_key)
        if row is None:
            return 100
        spin: Gtk.SpinButton = row["spin"]  # type: ignore[assignment]
        return max(0, min(100, int(round(spin.get_value()))))

    def _all_brightness(self) -> dict[str, int]:
        return {key: self._collect_brightness(key) for key in self.output_brightness_widgets}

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
        all_brightness = self._all_brightness()
        for output_key, values in all_values.items():
            self.config.set_output_values(output_key, values)
            self.config.set_output_brightness(output_key, all_brightness.get(output_key, 100))

        if not self.config.get_enabled():
            return False

        errors = self.gamma.apply_all_state(all_values, all_brightness)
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

    def _on_brightness_scale_changed(self, scale: Gtk.Scale, output_key: str) -> None:
        if self._syncing_controls:
            return
        row = self.output_brightness_widgets.get(output_key)
        if row is None:
            return
        spin: Gtk.SpinButton = row["spin"]  # type: ignore[assignment]
        value = max(BRIGHTNESS_MIN, min(BRIGHTNESS_MAX, round(scale.get_value())))
        if abs(spin.get_value() - value) > 0.001:
            self._syncing_controls = True
            spin.set_value(value)
            self._syncing_controls = False
        self._schedule_apply_all()
        self._update_output_debug(output_key)

    def _on_brightness_spin_changed(self, spin: Gtk.SpinButton, output_key: str) -> None:
        if self._syncing_controls:
            return
        row = self.output_brightness_widgets.get(output_key)
        if row is None:
            return
        scale: Gtk.Scale = row["scale"]  # type: ignore[assignment]
        value = max(BRIGHTNESS_MIN, min(BRIGHTNESS_MAX, round(spin.get_value())))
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
        finally:
            self._syncing_controls = False
        self._update_output_debug(output_key)

    def _set_output_brightness_ui(self, output_key: str, brightness: int) -> None:
        row = self.output_brightness_widgets.get(output_key)
        if row is None:
            return
        brightness = max(0, min(100, int(round(brightness))))
        self._syncing_controls = True
        try:
            scale: Gtk.Scale = row["scale"]  # type: ignore[assignment]
            spin: Gtk.SpinButton = row["spin"]  # type: ignore[assignment]
            scale.set_value(float(brightness))
            spin.set_value(float(brightness))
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
            "derived_scales",
            "profile_scales",
            "relative_brightness",
            "requested_relative_brightness",
            "luma_compensation",
            "color_spread",
            "requested_brightness",
            "reported_brightness",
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

    def _on_apply_single_clicked(self, _button: Gtk.Button, output_key: str) -> None:
        values = self._collect_values(output_key)
        brightness = self._collect_brightness(output_key)
        ok, message = self.gamma.apply_state(output_key, values, brightness)
        if not ok and message and self.banner_label is not None:
            self.banner_label.set_label(message)
        self.config.set_output_values(output_key, values)
        self.config.set_output_brightness(output_key, brightness)
        self._update_output_debug(output_key)
        self._update_banner()

    def _on_reset_single_clicked(self, _button: Gtk.Button, output_key: str) -> None:
        self._cancel_debounce()
        self._set_output_ui_values(output_key, RGBValues())
        self._set_output_brightness_ui(output_key, 100)
        ok, message = self.gamma.reset_output(output_key)
        if not ok and message and self.banner_label is not None:
            self.banner_label.set_label(message)
        if self.gamma.backend_requires_neutral_profile(output_key):
            self.config.set_output_values(output_key, RGBValues())
        else:
            self.config.set_output_values(output_key, RGBValues(red=1.0, green=1.0, blue=1.0))
        self.config.set_output_brightness(output_key, 100)
        self._update_output_debug(output_key)
        self._update_banner()

    def _on_apply_all_clicked(self, _button: Gtk.Button) -> None:
        if not self.config.get_enabled():
            self._update_banner()
            return
        all_values = self._all_values()
        all_brightness = self._all_brightness()
        errors = self.gamma.apply_all_state(all_values, all_brightness)
        for output_key, values in all_values.items():
            self.config.set_output_values(output_key, values)
            self.config.set_output_brightness(output_key, all_brightness.get(output_key, 100))
        for output_key in self.output_rows:
            self._update_output_debug(output_key)
        if errors and self.banner_label is not None:
            self.banner_label.set_label(" | ".join(errors))
        self._update_banner()

    def _on_reset_all_clicked(self, _button: Gtk.Button) -> None:
        self._cancel_debounce()
        for output_key in self.output_rows:
            self._set_output_ui_values(output_key, RGBValues())
            self._set_output_brightness_ui(output_key, 100)
        errors = self.gamma.reset_all()
        for output_key in self.output_rows:
            if self.gamma.backend_requires_neutral_profile(output_key):
                self.config.set_output_values(output_key, RGBValues())
            else:
                self.config.set_output_values(output_key, RGBValues(red=1.0, green=1.0, blue=1.0))
            self.config.set_output_brightness(output_key, 100)
            self._update_output_debug(output_key)
        if errors and self.banner_label is not None:
            self.banner_label.set_label(" | ".join(errors))
        self._update_banner()

    def _on_refresh_clicked(self, _button: Gtk.Button) -> None:
        self._cancel_debounce()
        self.gamma.shutdown()
        self.gamma = WaylandGammaController()
        self.gamma.connect()
        self._rebuild_outputs_ui()

    def _on_enabled_toggled(self, switch: Gtk.Switch, _pspec: object) -> None:
        self._cancel_debounce()
        enabled = switch.get_active()
        self.config.set_enabled(enabled)
        self.status_notifier.set_active(enabled)
        if not enabled:
            self.gamma.reset_all()
        else:
            self.gamma.apply_all_state(self._all_values(), self._all_brightness())
        for output_key in self.output_rows:
            self._update_output_debug(output_key)
        self._update_banner()

    def _on_autostart_toggled(self, switch: Gtk.Switch, _pspec: object) -> None:
        enabled = switch.get_active()
        self.config.set_autostart(enabled)
        set_autostart(enabled)

    def _reload_preset_combo(self) -> None:
        self.preset_combo.remove_all()
        for name in self.config.list_presets():
            self.preset_combo.append_text(name)
        if self.config.list_presets():
            self.preset_combo.set_active(0)

    def _ask_text(self, title: str, callback) -> None:
        if self.window is None:
            return
        dialog = Gtk.Dialog(title=title, transient_for=self.window, modal=True)
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button("OK", Gtk.ResponseType.OK)
        content = dialog.get_content_area()
        entry = Gtk.Entry()
        entry.set_hexpand(True)
        content.append(entry)

        def on_response(dlg: Gtk.Dialog, response: int) -> None:
            try:
                if response == Gtk.ResponseType.OK:
                    callback(entry.get_text())
            finally:
                dlg.destroy()

        dialog.connect("response", on_response)
        dialog.present()

    def _selected_preset(self) -> str:
        text = self.preset_combo.get_active_text()
        return text if text is not None else ""

    def _on_save_preset_clicked(self, _button: Gtk.Button) -> None:
        def save(name: str) -> None:
            self.config.save_preset(name, self._all_values())
            self._reload_preset_combo()

        self._ask_text("Save Preset", save)

    def _on_apply_preset_clicked(self, _button: Gtk.Button) -> None:
        name = self._selected_preset()
        if not name:
            return
        values = self.config.load_preset(name)
        brightness_values = self.config.load_preset_brightness(name)
        for output_key, rgb in values.items():
            if output_key not in self.output_rows:
                continue
            self._set_output_ui_values(output_key, rgb)
            self.config.set_output_values(output_key, rgb)
            self._set_output_brightness_ui(output_key, brightness_values.get(output_key, 100))
            self.config.set_output_brightness(output_key, brightness_values.get(output_key, 100))

        if self.config.get_enabled():
            self.gamma.apply_all_state(self._all_values(), self._all_brightness())
        for output_key in self.output_rows:
            self._update_output_debug(output_key)
        self._update_banner()

    def _on_delete_preset_clicked(self, _button: Gtk.Button) -> None:
        name = self._selected_preset()
        if not name:
            return
        self.config.delete_preset(name)
        self._reload_preset_combo()

    def _on_tray_activate(self) -> None:
        if self.window is not None:
            self.window.present()

    def _on_tray_secondary_activate(self) -> None:
        enabled = not self.config.get_enabled()
        self.config.set_enabled(enabled)
        self.status_notifier.set_active(enabled)
        if enabled:
            self.gamma.apply_all_state(self._all_values(), self._all_brightness())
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
