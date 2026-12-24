# Linux RGB Monitor - Agent Guide

## Project Goal
- Build a GTK4 Wayland app for Linux that adjusts RGB, contrast, gamma and saturation per monitor.
- Targets: GNOME and KDE Plasma on Wayland.

## Runtime Architecture
- UI: GTK4 and libadwaita (PyGObject). Use Adw widgets and stock style classes instead of custom CSS.
- Backends, in order: `zwlr_gamma_control_manager_v1` through `pywayland`, then Mutter D-Bus or KDE ICC profiles, starting with the running desktop's own.
- A backend method raises on failure; `WaylandGammaController.apply` turns that into a message for the UI.
- Persistence: JSON config in `~/.config/linux-rgb-monitor/config.json`.

## WORKING BACKENDS
- `mutter` backend is confirmed working for GNOME fallback paths and should be treated as stable.
- Use extra caution when touching backend selection or gamma-apply logic so Mutter behavior does not regress.
- `icc` backend is confirmed working on KDE Plasma 6.8, but it depends on KWin behavior, so re-check it after major Plasma updates.

### KDE ICC details
- KWin ignores the ICC path unless `colorProfileSource` is also `ICC` (Plasma 6.1+). Always set both in one `kscreen-doctor` call.
- `kscreen-doctor -j` does not report the profile source; it is parsed from `kscreen-doctor -o`.
- Saturation is an `MHC2` matrix tag in the generated profile, which KWin reads since Plasma 6.6.
- KWin ignores the SDR ICC profile while HDR or wide color gamut is enabled; the app reports this as an error.
- Mutter's `SetOutputCTM` D-Bus call returns success but does nothing in the native Wayland backend (checked in 51.2).

### GNOME saturation extension
- `src/linux_rgb_monitor/gnome_extension/` is copied into the user's GNOME extensions folder by the "Install" button under the Saturation slider. A new or updated copy loads at the next login.
- The app controls it over the session bus: `com.linuxrgbmonitor.Saturation`, `SetSaturation(connector, factor)` and `GetSaturation(connector)`.
- The shader is attached only while a monitor has non-neutral saturation; it keeps fullscreen windows composited during that time.
- `shell-version` lists only tested releases (51). `Shell.GLSLEffect` no longer exists there; use `Clutter.ShaderEffect`.
- Saturation math must stay identical to the KDE MHC2 matrix: linear light (gamma 2.2), BT.709 luminance.

## Key Modules
- `src/linux_rgb_monitor/gnome_saturation.py`: extension installer and D-Bus client.
- `src/linux_rgb_monitor/app.py`: window, application and the `--apply` command.
- `src/linux_rgb_monitor/wayland_gamma.py`: output discovery, backend selection and the wlroots gamma backend.
- `src/linux_rgb_monitor/mutter.py`: GNOME backend.
- `src/linux_rgb_monitor/kscreen.py`: KDE backend.
- `src/linux_rgb_monitor/icc_profile.py`: ICC profile builder for KDE.
- `src/linux_rgb_monitor/color.py`: curves and matrices shared by all backends.
- `src/linux_rgb_monitor/autostart.py`: the "Apply at Login" entry.
- `src/linux_rgb_monitor/protocols/wlr_gamma_control_unstable_v1.py`: protocol bindings for gamma control.
- `src/linux_rgb_monitor/config_store.py`: config persistence.

## Behavior Requirements
- Per-output RGB sliders with independent values.
- RGB slider defaults: Red=0, Green=0, Blue=0 means default colors (no change).
- RGB slider direction rule: moving a channel slider left to a negative value reduces that channel.
- Example rule: if Red is moved to -5, Red is reduced while Green and Blue remain at 0, so the image appears relatively more green/blue.
- Slider range rule: do not use positive numbers on RGB sliders. Current UI safety range is -50..0.
- Slider input rule: only integer values are allowed on RGB sliders.
- Saturation slider: integer -100..100, 0 means unchanged, -100 is grayscale.
- Saturation must be a real 3x3 channel mix. Per-channel curves cannot do it, so `mutter` uses the bundled GNOME Shell extension, and the slider is disabled on the `gamma` backend.
- Conflict warning when no backend can control an output or an output control fails. A working fallback is not a warning.
- Saved settings are applied when the window opens, when monitors change, and by `linux-rgb-monitor --apply`.
- Show a safety warning near sliders to discourage reducing all channels too far at once.

## Development Notes
- Keep code ASCII-only unless required by file content.
- Favor explicit error messages over silent failures.
- If compositor lacks gamma protocol, app should still launch and explain why controls cannot apply.

## External Files and Runtime Side Effects
- Any file read/written outside the project directory must be documented here.
- Current external paths used by this project:
  - `~/.config/linux-rgb-monitor/config.json`: persisted app state.
  - `~/.config/linux-rgb-monitor/icc/*.icc`: generated ICC profiles for KDE fallback backend.
  - `~/.config/linux-rgb-monitor/icc/*.previous.json`: ICC path and profile source from before the app applied its own, restored on reset.
  - `~/.local/share/gnome-shell/extensions/display-color-saturation@linuxrgbmonitor.com/`: GNOME extension, written only when the user clicks install.
  - `~/.config/autostart/com.linuxrgbmonitor.App.desktop`: exists only while "Apply at Login" is on.
  - GSettings `org.gnome.shell` `enabled-extensions` and `disabled-extensions`: updated by the same button.
  - `/tmp/linux-rgb-monitor.log`: optional runtime log when started with nohup for testing.
- If new external paths are introduced, update this section in the same change.

## Error Handling and Terminal Verifiability
- Error handling must be explicit and user-visible in both GUI and terminal logs.
- Critical operations (Wayland connection, gamma apply, `kscreen-doctor` calls, D-Bus calls) must:
  - catch and surface actionable errors,
  - avoid crashing the app on recoverable failures,
  - include enough context to verify from terminal commands.
- For backend commands, prefer post-apply verification where possible (for example, re-query `kscreen-doctor -j` after setting ICC paths).
- Add or keep smoke-testable paths so core behavior can be validated from terminal without manual UI introspection.

## Local Run
- Install dependencies (distribution packages may be preferred): GTK4 and libadwaita (1.5+) GI bindings, `pywayland`, `dbus-next`.
- Run:
  - `python3 -m linux_rgb_monitor`
  - `python3 -m linux_rgb_monitor --apply` applies the saved settings without a window; the exit code reports success.

## Validation
- Run `PYTHONPATH=src python3 -m unittest discover -s tests`.
- Confirm outputs are listed.
- Move sliders and verify color changes on supported outputs.
- Confirm warning appears when protocol unavailable or control is conflicted.
