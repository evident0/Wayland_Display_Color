"""GNOME backend: gamma ramps through Mutter, saturation through our Shell extension."""
from __future__ import annotations

from dbus_next import Message, MessageType
from dbus_next.glib import MessageBus

from . import gnome_saturation
from .color import rgb_curves
from .models import RGBValues

SERVICE = "org.gnome.Mutter.DisplayConfig"
OBJECT_PATH = "/org/gnome/Mutter/DisplayConfig"


class MutterBackend:
    def __init__(self) -> None:
        self.supports_saturation = False
        self._bus: MessageBus | None = None

    def load_outputs(self) -> dict[str, int]:
        """Return the gamma ramp size of each controllable output, or raise."""
        serial, crtcs = self._resources()
        sizes: dict[str, int] = {}
        for name, crtc in crtcs.items():
            try:
                size = len(self._call("GetCrtcGamma", "uu", [serial, crtc])[0])
            except RuntimeError:
                continue  # This output has no gamma ramp; others still might.
            if size > 0:
                sizes[name] = size
        self.refresh_saturation_support()
        return sizes

    def refresh_saturation_support(self) -> bool:
        self.supports_saturation = gnome_saturation.is_running(self.send)
        return self.supports_saturation

    def apply(self, name: str, gamma_size: int, values: RGBValues) -> None:
        # The CRTC can change when monitors are reconfigured, so look it up every time.
        serial, crtcs = self._resources()
        if name not in crtcs:
            raise RuntimeError(f"Mutter has no active display controller for {name}")
        self._call("SetCrtcGamma", "uuaqaqaq", [serial, crtcs[name], *rgb_curves(gamma_size, values)])
        if self.supports_saturation:
            gnome_saturation.set_saturation(self.send, name, values.saturation)

    def send(self, message: Message) -> Message:
        if self._bus is None:
            self._bus = MessageBus().connect_sync()
        return self._bus.call_sync(message)

    def close(self) -> None:
        if self._bus is not None:
            self._bus.disconnect()
            self._bus = None

    def _resources(self) -> tuple[int, dict[str, int]]:
        body = self._call("GetResources")
        # Each output is (id, winsys_id, current_crtc, possible_crtcs, name, ...).
        crtcs = {str(output[4]): int(output[2]) for output in body[2] if int(output[2]) >= 0}
        return int(body[0]), crtcs

    def _call(self, member: str, signature: str = "", body: list[object] | None = None) -> list:
        reply = self.send(
            Message(
                destination=SERVICE,
                path=OBJECT_PATH,
                interface=SERVICE,
                member=member,
                signature=signature,
                body=body or [],
            )
        )
        if reply.message_type != MessageType.METHOD_RETURN:
            detail = reply.body[0] if reply.body else reply.error_name
            raise RuntimeError(f"Mutter {member} failed: {detail}")
        return reply.body
