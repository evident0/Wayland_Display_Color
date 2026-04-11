# Linux RGB Monitor

Linux RGB Monitor is a GTK4 app for Wayland that gives per-monitor Red/Green/Blue controls.

Phase 1 target is KDE Plasma on Wayland. It supports:

- Per-output RGB sliders.
- Presets (save/apply/delete).
- KDE StatusNotifierItem tray integration.
- Optional autostart entry.
- Conflict warnings when gamma control is unavailable.

## Requirements

- Python 3.10+
- GTK4 + PyGObject (`python3-gobject`, `gtk4` package names vary by distro)
- `pywayland`
- `dbus-next`

Install Python dependencies:

```bash
python3 -m pip install --user -e .
```

## Run

```bash
python3 -m linux_rgb_monitor
```

or after install:

```bash
linux-rgb-monitor
```

## Notes

- This app uses Wayland gamma control (`zwlr_gamma_control_manager_v1`) if the compositor exposes it.
- On GNOME systems where wlroots gamma-control is not exposed, it falls back to Mutter DisplayConfig D-Bus (`SetCrtcGamma`) for per-output RGB control.
- On KDE systems where gamma-control is not exposed, it falls back to KScreen ICC profile application for coarse RGB adjustments.
- If Mutter fallback cannot be used, it can fall back to colord ICC profile application for coarse RGB adjustments.
- If another client controls gamma for an output, that output will report a conflict and sliders may not apply.
- In phase 1, the app does not automatically inhibit KDE Night Light. It only reports a warning when Night Light appears active.
- Slider range is `-100..0` with integer steps only.
- `0` means default channel value.
- Negative values reduce that channel; there are no positive UI values.
- Example: Red `-5` reduces Red while Green and Blue remain unchanged.
- At neutral (`R=0`, `G=0`, `B=0`), the KDE ICC fallback backend clears the ICC profile path so the display returns to compositor baseline.
- A per-output Brightness control (`0..100`) is available above RGB sliders for testing and is applied via `kscreen-doctor` where available.
- On Mutter fallback (GNOME), brightness is applied via DisplayConfig `SetBacklight` when available.
- On colord fallback (GNOME), brightness cannot be changed via colord and the brightness control is treated as informational/no-op.

## Config

State is stored in:

`~/.config/linux-rgb-monitor/config.json`

## Troubleshooting

- If no outputs are controllable, check that your compositor exposes gamma control.
- If warnings indicate control conflict, disable other color tools and retry.
