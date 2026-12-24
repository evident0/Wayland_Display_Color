"""Optional login entry that re-applies saved settings without opening the window."""
from __future__ import annotations

import shutil
import sys
from pathlib import Path


def _entry_path() -> Path:
    return Path.home() / ".config" / "autostart" / "com.linuxrgbmonitor.App.desktop"


def is_enabled() -> bool:
    return _entry_path().is_file()


def set_enabled(enabled: bool) -> None:
    path = _entry_path()
    if not enabled:
        path.unlink(missing_ok=True)
        return
    program = shutil.which("linux-rgb-monitor")
    command = f'"{program}"' if program else f'"{sys.executable}" -m linux_rgb_monitor'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Display Color\n"
        "Comment=Apply saved display colors at login\n"
        f"Exec={command} --apply\n"
        "NoDisplay=true\n",
        encoding="utf-8",
    )
