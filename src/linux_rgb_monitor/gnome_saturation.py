"""Client and installer for the bundled GNOME Shell saturation extension.

Mutter offers no color matrix to normal apps, so the extension applies one as a
shader inside GNOME Shell and exposes it on the session bus.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Callable

from dbus_next import Message, MessageType

SOURCE_DIR = Path(__file__).parent / "gnome_extension"
UUID = json.loads((SOURCE_DIR / "metadata.json").read_text(encoding="utf-8"))["uuid"]
SERVICE = "com.linuxrgbmonitor.Saturation"
OBJECT_PATH = "/com/linuxrgbmonitor/Saturation"

BusCall = Callable[[Message], Message]


def _call(call: BusCall, member: str, signature: str, body: list[object]) -> list:
    reply = call(
        Message(
            destination=SERVICE,
            path=OBJECT_PATH,
            interface=SERVICE,
            member=member,
            signature=signature,
            body=body,
        )
    )
    if reply.message_type != MessageType.METHOD_RETURN:
        raise RuntimeError(str(reply.body[0]) if reply.body else str(reply.error_name))
    return reply.body


def get_saturation(call: BusCall, connector: str) -> float:
    return float(_call(call, "GetSaturation", "s", [connector])[0])


def is_running(call: BusCall) -> bool:
    try:
        get_saturation(call, "")
        return True
    except Exception:
        return False


def set_saturation(call: BusCall, connector: str, factor: float) -> None:
    try:
        _call(call, "SetSaturation", "sd", [connector, float(factor)])
        actual = get_saturation(call, connector)
    except Exception as exc:
        raise RuntimeError(f"GNOME saturation extension failed: {exc}") from exc
    if abs(actual - factor) > 0.0005:
        raise RuntimeError(f"GNOME saturation extension reports {actual:.3f} instead of {factor:.3f}")


def installed_dir() -> Path:
    return Path.home() / ".local" / "share" / "gnome-shell" / "extensions" / UUID


def is_installed() -> bool:
    return (installed_dir() / "extension.js").is_file()


def is_current() -> bool:
    """Whether the installed copy matches the one bundled with this app."""
    try:
        return all(
            (installed_dir() / source.name).read_bytes() == source.read_bytes()
            for source in SOURCE_DIR.iterdir()
            if source.is_file()
        )
    except OSError:
        return False


def install() -> None:
    """Copy the extension and enable it. GNOME Shell loads it at the next login."""
    from gi.repository import Gio

    try:
        shutil.copytree(SOURCE_DIR, installed_dir(), dirs_exist_ok=True)
    except OSError as exc:
        raise RuntimeError(f"Could not install the GNOME extension: {exc}") from exc

    source = Gio.SettingsSchemaSource.get_default()
    if source is None or source.lookup("org.gnome.shell", True) is None:
        raise RuntimeError("GNOME Shell settings are not available")
    settings = Gio.Settings.new("org.gnome.shell")
    disabled = settings.get_strv("disabled-extensions")
    if UUID in disabled:
        settings.set_strv("disabled-extensions", [item for item in disabled if item != UUID])
    enabled = settings.get_strv("enabled-extensions")
    if UUID not in enabled and not settings.set_strv("enabled-extensions", [*enabled, UUID]):
        raise RuntimeError("Could not enable the GNOME extension in settings")
    Gio.Settings.sync()
    if settings.get_boolean("disable-user-extensions"):
        raise RuntimeError("Extension installed, but user extensions are turned off in GNOME")
