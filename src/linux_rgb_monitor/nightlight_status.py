from __future__ import annotations

from dbus_next import Message, MessageType
from dbus_next.glib import MessageBus


class NightLightStatus:
    SERVICE = "org.kde.KWin.NightLight"
    PATH = "/org/kde/KWin/NightLight"
    PROPS = "org.freedesktop.DBus.Properties"
    IFACE = "org.kde.KWin.NightLight"

    def __init__(self) -> None:
        self._bus: MessageBus | None = None

    def _ensure_bus(self) -> MessageBus:
        if self._bus is None:
            self._bus = MessageBus().connect_sync()
        return self._bus

    def _get_bool_property(self, name: str) -> bool | None:
        try:
            bus = self._ensure_bus()
            reply = bus.call_sync(
                Message(
                    destination=self.SERVICE,
                    path=self.PATH,
                    interface=self.PROPS,
                    member="Get",
                    signature="ss",
                    body=[self.IFACE, name],
                )
            )
            if reply is None or reply.message_type != MessageType.METHOD_RETURN or not reply.body:
                return None
            variant = reply.body[0]
            return bool(getattr(variant, "value", None))
        except Exception:
            return None

    def looks_active(self) -> bool:
        enabled = self._get_bool_property("enabled")
        running = self._get_bool_property("running")

        if enabled is None and running is None:
            return False
        if running is True:
            return True
        return bool(enabled)
