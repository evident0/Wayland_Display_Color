from __future__ import annotations

import signal
import sys
import time

import gi

gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from . import __version__, autostart, gnome_saturation
from .color import NEUTRAL_TOLERANCE
from .config_store import ConfigStore
from .models import LIMITS, OutputInfo, RGBValues
from .wayland_gamma import WaylandGammaController

APP_ID = "com.linuxrgbmonitor.App"
APP_NAME = "Display Color"
APPLY_DELAY_MS = 120
MONITOR_CHANGE_DELAY_MS = 1000
LOGIN_WAIT_SECONDS = 20
RGB_CHANNELS = ("red", "green", "blue")
TONE_CHANNELS = ("contrast", "gamma", "saturation")
BACKEND_NAMES = {
    "gamma": "Wayland gamma control",
    "mutter": "GNOME (Mutter)",
    "icc": "KDE (ICC profile)",
}


def log_error(message: str) -> None:
    print(f"linux-rgb-monitor: {message}", file=sys.stderr, flush=True)


def slider_range(channel: str) -> tuple[int, int]:
    # RGB channels can only be reduced, and not so far that the screen goes dark.
    return (-50, 0) if channel in RGB_CHANNELS else (-100, 100)


def factor_to_slider(channel: str, factor: float) -> int:
    """Map a factor to slider units, where 0 is unchanged and +-100 are the limits."""
    minimum, maximum = LIMITS[channel]
    span = maximum - 1.0 if factor > 1.0 else 1.0 - minimum
    lower, upper = slider_range(channel)
    return max(lower, min(upper, round((factor - 1.0) / span * 100.0)))


def slider_to_factor(channel: str, position: float) -> float:
    minimum, maximum = LIMITS[channel]
    span = maximum - 1.0 if position > 0 else 1.0 - minimum
    return 1.0 + round(position) / 100.0 * span


class OutputPanel:
    """The preference groups that control a single monitor."""

    def __init__(self, window: "MainWindow", info: OutputInfo, values: RGBValues) -> None:
        self.window = window
        self.controller = window.controller
        self.name = info.name
        self.adjustments: dict[str, Gtk.Adjustment] = {}
        self.rows: dict[str, Gtk.Widget] = {}
        self._labels = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)

        details = info.description or " ".join(part for part in (info.make, info.model) if part)
        backend = BACKEND_NAMES.get(info.backend, "No color control")
        main = Adw.PreferencesGroup(
            title=GLib.markup_escape_text(info.name),
            description=GLib.markup_escape_text(" \u00b7 ".join(part for part in (details, backend) if part)),
        )
        self.reset_button = Gtk.Button(label="Reset", valign=Gtk.Align.CENTER, css_classes=["flat"])
        self.reset_button.connect("clicked", lambda _button: window.reset_output(self.name))
        main.set_header_suffix(self.reset_button)

        if info.conflict:
            main.add(Adw.ActionRow(title=GLib.markup_escape_text(info.conflict), css_classes=["error"]))
        for channel in RGB_CHANNELS:
            main.add(self._slider_row(channel, values))

        tone = Adw.PreferencesGroup(
            description="Avoid lowering red, green and blue together: the screen can become hard to see."
        )
        for channel in TONE_CHANNELS:
            tone.add(self._slider_row(channel, values))
        self._add_saturation_status(tone)

        self.details_label = Gtk.Label(
            xalign=0,
            wrap=True,
            selectable=True,
            css_classes=["monospace", "caption"],
            margin_top=12,
            margin_bottom=12,
            margin_start=12,
            margin_end=12,
        )
        details_row = Adw.ExpanderRow(title="Technical Details")
        details_row.add_row(Gtk.ListBoxRow(child=self.details_label, activatable=False))
        tone.add(details_row)

        self.groups = (main, tone)
        self.refresh_details()

    def set_active(self, active: bool) -> None:
        saturation_ready = not self.controller.saturation_unavailable_reason(self.name)
        for channel, row in self.rows.items():
            row.set_sensitive(active and (channel != "saturation" or saturation_ready))
        self.reset_button.set_sensitive(active)

    def _slider_row(self, channel: str, values: RGBValues) -> Gtk.Widget:
        lower, upper = slider_range(channel)
        # The slider and the number field share one adjustment, so they never disagree.
        adjustment = Gtk.Adjustment(
            lower=lower,
            upper=upper,
            step_increment=1,
            page_increment=5,
            value=factor_to_slider(channel, getattr(values, channel)),
        )
        adjustment.connect("value-changed", lambda _adjustment: self.window.on_values_changed(self.name))
        self.adjustments[channel] = adjustment

        title = channel.capitalize()
        label = Gtk.Label(label=title, xalign=0)
        self._labels.add_widget(label)
        scale = Gtk.Scale(adjustment=adjustment, hexpand=True, draw_value=False, round_digits=0)
        if lower < 0 < upper:
            scale.add_mark(0, Gtk.PositionType.BOTTOM, None)
            scale.set_has_origin(False)
        spin = Gtk.SpinButton(adjustment=adjustment, digits=0, numeric=True, valign=Gtk.Align.CENTER, width_chars=4)
        for widget in (scale, spin):
            widget.update_property([Gtk.AccessibleProperty.LABEL], [title])

        box = Gtk.Box(spacing=12, margin_top=8, margin_bottom=8, margin_start=12, margin_end=12)
        for widget in (label, scale, spin):
            box.append(widget)
        row = Adw.PreferencesRow(title=title, child=box, activatable=False, focusable=False)
        self.rows[channel] = row
        return row

    def _add_saturation_status(self, group: Adw.PreferencesGroup) -> None:
        reason = self.controller.saturation_unavailable_reason(self.name)
        action = self.controller.extension_action(self.name)
        if not reason and not action:
            return
        row = Adw.ActionRow(
            title="Saturation" if reason else "GNOME Extension Update",
            subtitle=reason or "A new version of the saturation extension is available",
        )
        if action:
            button = Gtk.Button(label=action.capitalize(), valign=Gtk.Align.CENTER, css_classes=["suggested-action"])
            button.connect("clicked", lambda _button: self.window.install_extension())
            row.add_suffix(button)
        group.add(row)

    def values(self) -> RGBValues:
        return RGBValues(
            **{channel: slider_to_factor(channel, item.get_value()) for channel, item in self.adjustments.items()}
        )

    def set_values(self, values: RGBValues) -> None:
        for channel, adjustment in self.adjustments.items():
            adjustment.set_value(factor_to_slider(channel, getattr(values, channel)))

    def refresh_details(self) -> None:
        snapshot = self.controller.get_debug_snapshot(self.name, self.values())
        self.details_label.set_label("\n".join(f"{key}: {value}" for key, value in snapshot.items()))


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application, config: ConfigStore, controller: WaylandGammaController) -> None:
        super().__init__(application=app, title=APP_NAME, default_width=640, default_height=760)
        self.set_size_request(360, 300)
        self.config = config
        self.controller = controller
        # Outputs without color control also get a panel, which explains why.
        self.panels: dict[str, OutputPanel] = {}
        self._changed: set[str] = set()
        self._apply_id = 0
        self._monitors_id = 0
        self._watch_id = 0

        menu = Gio.Menu()
        menu.append(f"About {APP_NAME}", "app.about")
        header = Adw.HeaderBar()
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="Main Menu"))

        self.banner = Adw.Banner()
        self.page_holder = Adw.Bin(vexpand=True)
        view = Adw.ToolbarView(content=self.page_holder)
        view.add_top_bar(header)
        view.add_top_bar(self.banner)
        self.toasts = Adw.ToastOverlay(child=view)
        self.set_content(self.toasts)

        self._gdk_monitors = Gdk.Display.get_default().get_monitors()
        self._monitors_handler = self._gdk_monitors.connect("items-changed", self._on_monitors_changed)
        self.connect("close-request", self._on_close_request)
        self.reload()

    # Building the page

    def reload(self) -> None:
        """Reconnect, rebuild every monitor panel and apply the saved settings."""
        self.flush()
        self._stop_watch()
        self.controller.connect()
        fd = self.controller.get_fd()
        if fd is not None:
            conditions = GLib.IOCondition.IN | GLib.IOCondition.HUP | GLib.IOCondition.ERR
            self._watch_id = GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, fd, conditions, self._on_wayland_event)
        self._build_page()
        for info in self.controller.list_outputs():
            if info.conflict:
                log_error(f"{info.name}: {info.conflict}")
        self.show_errors(self._apply(self._supported()) if self.config.get_enabled() else [])

    def _supported(self) -> list[str]:
        return [info.name for info in self.controller.list_outputs() if info.supported]

    def _build_page(self) -> None:
        self.panels = {
            info.name: OutputPanel(self, info, self.config.get_output_values(info.name))
            for info in self.controller.list_outputs()
        }
        if not self.panels:
            self.page_holder.set_child(
                Adw.StatusPage(
                    icon_name="video-display-symbolic",
                    title="No Monitors Found",
                    description=GLib.markup_escape_text(self.controller.error_message),
                )
            )
            return

        general = Adw.PreferencesGroup()
        enabled = Adw.SwitchRow(
            title="Color Adjustments",
            subtitle="Turn off to see the original colors",
            active=self.config.get_enabled(),
        )
        enabled.connect("notify::active", self._on_enabled_toggled)
        general.add(enabled)
        if any(info.backend == "mutter" for info in self.controller.list_outputs()):
            login = Adw.SwitchRow(
                title="Apply at Login",
                subtitle="GNOME forgets color adjustments when you log out",
                active=autostart.is_enabled(),
            )
            login.connect("notify::active", self._on_autostart_toggled)
            general.add(login)

        page = Adw.PreferencesPage()
        page.add(general)
        for panel in self.panels.values():
            for group in panel.groups:
                page.add(group)
        self.page_holder.set_child(page)
        self._update_sensitivity()

    def _update_sensitivity(self) -> None:
        enabled = self.config.get_enabled()
        supported = self._supported()
        for name, panel in self.panels.items():
            panel.set_active(enabled and name in supported)

    def show_errors(self, errors: list[str]) -> None:
        for error in errors:
            log_error(error)
        messages = [self.controller.error_message, *errors]
        text = "\n".join(message for message in messages if message)
        self.banner.set_title(text)
        self.banner.set_revealed(bool(text))

    # Applying values

    def on_values_changed(self, name: str) -> None:
        self._changed.add(name)
        if self._apply_id:
            GLib.source_remove(self._apply_id)
        self._apply_id = GLib.timeout_add(APPLY_DELAY_MS, self._on_apply_timeout)

    def _on_apply_timeout(self) -> bool:
        self._apply_id = 0
        self.flush()
        return GLib.SOURCE_REMOVE

    def flush(self) -> None:
        """Save and apply slider changes that are still waiting for the timeout."""
        if self._apply_id:
            GLib.source_remove(self._apply_id)
            self._apply_id = 0
        changed = [name for name in self._changed if name in self.panels]
        self._changed.clear()
        if not changed:
            return
        errors = self._save(changed)
        if self.config.get_enabled():
            errors += self._apply(changed)
        self.show_errors(errors)

    def _save(self, names) -> list[str]:
        try:
            for name in names:
                self.config.set_output_values(name, self.panels[name].values())
        except OSError as exc:
            return [f"Could not save settings: {exc}"]
        return []

    def _apply(self, names) -> list[str]:
        errors = self.controller.apply_all({name: self.panels[name].values() for name in names})
        for name in names:
            self.panels[name].refresh_details()
        return errors

    def reset_output(self, name: str) -> None:
        self.panels[name].set_values(RGBValues())
        self._changed.add(name)
        self.flush()

    # Event handlers

    def _on_enabled_toggled(self, row: Adw.SwitchRow, _pspec: object) -> None:
        self.flush()
        errors: list[str] = []
        try:
            self.config.set_enabled(row.get_active())
        except OSError as exc:
            errors.append(f"Could not save settings: {exc}")
        if row.get_active():
            errors += self._apply(self._supported())
        else:
            errors += self.controller.apply_all({name: RGBValues() for name in self._supported()})
        self._update_sensitivity()
        self.show_errors(errors)

    def _on_autostart_toggled(self, row: Adw.SwitchRow, _pspec: object) -> None:
        try:
            autostart.set_enabled(row.get_active())
        except OSError as exc:
            self.show_errors([f"Could not change the login setting: {exc}"])

    def install_extension(self) -> None:
        errors: list[str] = []
        try:
            gnome_saturation.install()
            self.toasts.add_toast(Adw.Toast(title="Extension installed. Log out and back in to finish."))
        except RuntimeError as exc:
            errors.append(str(exc))
        self.flush()
        self._build_page()
        self.show_errors(errors)

    def _on_monitors_changed(self, *_args: object) -> None:
        # Wait for the compositor to settle; docking emits several changes in a row.
        if self._monitors_id:
            GLib.source_remove(self._monitors_id)
        self._monitors_id = GLib.timeout_add(MONITOR_CHANGE_DELAY_MS, self._on_monitors_settled)

    def _on_monitors_settled(self) -> bool:
        self._monitors_id = 0
        self.reload()
        return GLib.SOURCE_REMOVE

    def _on_wayland_event(self, _fd: int, _condition: GLib.IOCondition, *_data: object) -> bool:
        before = [info.conflict for info in self.controller.list_outputs()]
        try:
            self.controller.dispatch()
        except Exception as exc:
            self._watch_id = 0
            self.show_errors([f"Lost the Wayland connection: {exc}"])
            return GLib.SOURCE_REMOVE
        if [info.conflict for info in self.controller.list_outputs()] != before:
            self._build_page()
        return GLib.SOURCE_CONTINUE

    def _stop_watch(self) -> None:
        if self._watch_id:
            GLib.source_remove(self._watch_id)
            self._watch_id = 0

    def _on_close_request(self, _window: Gtk.Window) -> bool:
        self.flush()
        self._stop_watch()
        if self._monitors_id:
            GLib.source_remove(self._monitors_id)
            self._monitors_id = 0
        self._gdk_monitors.disconnect(self._monitors_handler)
        self.controller.shutdown()
        return False


class DisplayColorApplication(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID)
        GLib.set_application_name(APP_NAME)

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        for name, handler, shortcut in (
            ("about", self._on_about, None),
            ("quit", self._on_quit, "<Control>q"),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", handler)
            self.add_action(action)
            if shortcut:
                self.set_accels_for_action(f"app.{name}", [shortcut])
        for signal_number in (signal.SIGINT, signal.SIGTERM):
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal_number, self._on_quit)

    def do_activate(self) -> None:
        window = self.get_active_window() or MainWindow(self, ConfigStore(), WaylandGammaController())
        window.present()

    def _on_quit(self, *_args: object) -> bool:
        for window in self.get_windows():
            window.close()
        return GLib.SOURCE_CONTINUE

    def _on_about(self, *_args: object) -> None:
        Adw.AboutDialog(
            application_name=APP_NAME,
            application_icon="video-display",
            version=__version__,
            comments="Per-monitor color adjustments for Wayland",
            website="https://github.com/evident0/Wayland_Display_Color",
        ).present(self.get_active_window())


def apply_saved_settings() -> int:
    """Apply the saved settings without a window, for login and terminal use."""
    config = ConfigStore()
    if not config.get_enabled():
        print("Color adjustments are turned off; nothing to apply.")
        return 0

    controller = WaylandGammaController()
    try:
        controller.connect()
        outputs = []
        for info in controller.list_outputs():
            if info.supported:
                outputs.append(info)
            else:
                log_error(f"{info.name}: {info.conflict}")
        values = {info.name: config.get_output_values(info.name) for info in outputs}
        if any(info.backend == "gamma" for info in outputs):
            log_error("This compositor drops color adjustments when the app exits; keep the window open instead.")
            return 1

        # At login GNOME Shell may still be loading its extensions.
        needs_extension = any(
            info.backend == "mutter" and abs(values[info.name].saturation - 1.0) >= NEUTRAL_TOLERANCE
            for info in outputs
        )
        if needs_extension and gnome_saturation.is_installed():
            deadline = time.monotonic() + LOGIN_WAIT_SECONDS
            while not controller.mutter.refresh_saturation_support() and time.monotonic() < deadline:
                time.sleep(0.5)

        errors = controller.apply_all(values)
        if needs_extension and not controller.mutter.supports_saturation:
            errors.append("Saturation was not applied: the GNOME extension is not running")
        if controller.error_message:
            errors.insert(0, controller.error_message)
        elif not outputs:
            errors.append("No monitor with color control was found")
        for error in errors:
            log_error(error)
        if not errors:
            print(f"Applied saved colors to: {', '.join(values)}")
        return 1 if errors else 0
    finally:
        controller.shutdown()


def main() -> int:
    if "--apply" in sys.argv[1:]:
        return apply_saved_settings()
    return DisplayColorApplication().run(sys.argv)
