from __future__ import annotations

from pathlib import Path


AUTOSTART_PATH = Path.home() / ".config" / "autostart" / "linux-rgb-monitor.desktop"


def set_autostart(enabled: bool, exec_cmd: str = "linux-rgb-monitor") -> None:
    AUTOSTART_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not enabled:
        if AUTOSTART_PATH.exists():
            AUTOSTART_PATH.unlink()
        return

    content = "\n".join(
        [
            "[Desktop Entry]",
            "Type=Application",
            "Version=1.0",
            "Name=Linux RGB Monitor",
            "Comment=Per-monitor RGB control for Wayland",
            f"Exec={exec_cmd}",
            "Terminal=false",
            "X-KDE-autostart-after=panel",
            "X-GNOME-Autostart-enabled=true",
        ]
    )
    AUTOSTART_PATH.write_text(content + "\n", encoding="utf-8")
