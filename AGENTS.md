# Linux RGB Monitor - Agent Guide

## Project Goal
- Build a GTK4 Wayland app for Linux that adjusts Red/Green/Blue channels per monitor.
- Phase 1 target: KDE Plasma on Wayland, core RGB controls, and conflict warnings.

## Runtime Architecture
- UI: GTK4 (PyGObject).
- Wayland control path: `pywayland` + `zwlr_gamma_control_manager_v1`.
- Persistence: JSON config in `~/.config/linux-rgb-monitor/config.json`.

## WORKING BACKENDS
- `mutter` backend is confirmed working for GNOME fallback paths and should be treated as stable.
- Use extra caution when touching backend selection or gamma-apply logic so Mutter behavior does not regress.
- `icc` backend remains less reliable/compositor-dependent and should not be treated as the primary validated path.

## Key Modules
- `src/linux_rgb_monitor/app.py`: GTK application and UI logic.
- `src/linux_rgb_monitor/wayland_gamma.py`: output discovery and gamma ramp apply.
- `src/linux_rgb_monitor/protocols/wlr_gamma_control_unstable_v1.py`: protocol bindings for gamma control.
- `src/linux_rgb_monitor/config_store.py`: config persistence.

## Behavior Requirements
- Per-output RGB sliders with independent values.
- RGB slider defaults: Red=0, Green=0, Blue=0 means default colors (no change).
- RGB slider direction rule: moving a channel slider left to a negative value reduces that channel.
- Example rule: if Red is moved to -5, Red is reduced while Green and Blue remain at 0, so the image appears relatively more green/blue.
- Slider range rule: do not use positive numbers on RGB sliders. Current UI safety range is -50..0.
- Slider input rule: only integer values are allowed on RGB sliders.
- Conflict warning when gamma protocol is unavailable or an output control fails.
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
- Install dependencies (distribution packages may be preferred): GTK4 GI bindings, `pywayland`, `dbus-next`.
- Run:
  - `python3 -m linux_rgb_monitor`

## Validation
- Confirm outputs are listed.
- Move sliders and verify color changes on supported outputs.
- Confirm warning appears when protocol unavailable or control is conflicted.
