from collections.abc import Callable

from dbus_next import Message, MessageType
from dbus_next.constants import PropertyAccess
from dbus_next.glib import MessageBus
from dbus_next.service import ServiceInterface, dbus_property, method


WATCHER_SERVICE = "org.kde.StatusNotifierWatcher"
WATCHER_PATH = "/StatusNotifierWatcher"
WATCHER_IFACE = "org.kde.StatusNotifierWatcher"


class _StatusNotifierItem(ServiceInterface):
    def __init__(
        self,
        app_id: str,
        title: str,
        icon_name: str,
        on_activate: Callable[[], None],
        on_secondary_activate: Callable[[], None],
        on_context_menu: Callable[[], None],
    ) -> None:
        super().__init__("org.kde.StatusNotifierItem")
        self._id = app_id
        self._title = title
        self._icon_name = icon_name
        self._status = "Active"
        self._on_activate = on_activate
        self._on_secondary_activate = on_secondary_activate
        self._on_context_menu = on_context_menu

    @dbus_property(access=PropertyAccess.READ)
    def Category(self) -> "s":
        return "ApplicationStatus"

    @dbus_property(access=PropertyAccess.READ)
    def Id(self) -> "s":
        return self._id

    @dbus_property(access=PropertyAccess.READ)
    def Title(self) -> "s":
        return self._title

    @dbus_property(access=PropertyAccess.READ)
    def Status(self) -> "s":
        return self._status

    @dbus_property(access=PropertyAccess.READ)
    def WindowId(self) -> "i":
        return 0

    @dbus_property(access=PropertyAccess.READ)
    def IconThemePath(self) -> "s":
        return ""

    @dbus_property(access=PropertyAccess.READ)
    def Menu(self) -> "o":
        return "/NO_DBUSMENU"

    @dbus_property(access=PropertyAccess.READ)
    def ItemIsMenu(self) -> "b":
        return False

    @dbus_property(access=PropertyAccess.READ)
    def IconName(self) -> "s":
        return self._icon_name

    @dbus_property(access=PropertyAccess.READ)
    def IconPixmap(self) -> "a(iiay)":
        return []

    @dbus_property(access=PropertyAccess.READ)
    def OverlayIconName(self) -> "s":
        return ""

    @dbus_property(access=PropertyAccess.READ)
    def OverlayIconPixmap(self) -> "a(iiay)":
        return []

    @dbus_property(access=PropertyAccess.READ)
    def AttentionIconName(self) -> "s":
        return ""

    @dbus_property(access=PropertyAccess.READ)
    def AttentionIconPixmap(self) -> "a(iiay)":
        return []

    @dbus_property(access=PropertyAccess.READ)
    def AttentionMovieName(self) -> "s":
        return ""

    @dbus_property(access=PropertyAccess.READ)
    def ToolTip(self) -> "(sa(iiay)ss)":
        return ["", [], self._title, self._title]

    @method()
    def ProvideXdgActivationToken(self, token: "s") -> "":
        _ = token
        return None

    @method()
    def ContextMenu(self, x: "i", y: "i") -> "":
        _ = (x, y)
        self._on_context_menu()
        return None

    @method()
    def Activate(self, x: "i", y: "i") -> "":
        _ = (x, y)
        self._on_activate()
        return None

    @method()
    def SecondaryActivate(self, x: "i", y: "i") -> "":
        _ = (x, y)
        self._on_secondary_activate()
        return None

    @method()
    def Scroll(self, delta: "i", orientation: "s") -> "":
        _ = (delta, orientation)
        return None

    def set_status(self, status: str) -> None:
        if status == self._status:
            return
        self._status = status
        self.emit_properties_changed({"Status": self._status})


class StatusNotifier:
    def __init__(
        self,
        on_activate: Callable[[], None],
        on_secondary_activate: Callable[[], None],
        on_context_menu: Callable[[], None],
        app_id: str = "linux-rgb-monitor",
    ) -> None:
        self._on_activate = on_activate
        self._on_secondary_activate = on_secondary_activate
        self._on_context_menu = on_context_menu
        self._app_id = app_id
        self._bus: MessageBus | None = None
        self._item: _StatusNotifierItem | None = None
        self.available = False
        self.error_message = ""

    def start(self) -> bool:
        try:
            self._bus = MessageBus().connect_sync()
            service_name = f"org.kde.StatusNotifierItem-{self._app_id}"
            self._bus.request_name_sync(service_name)

            self._item = _StatusNotifierItem(
                app_id=self._app_id,
                title="Linux RGB Monitor",
                icon_name="preferences-desktop-color",
                on_activate=self._on_activate,
                on_secondary_activate=self._on_secondary_activate,
                on_context_menu=self._on_context_menu,
            )
            self._bus.export("/StatusNotifierItem", self._item)
            ok = self._register_with_watcher(service_name)
            self.available = ok
            if not ok:
                self.error_message = "KDE StatusNotifierWatcher not available"
            return ok
        except Exception as exc:
            self.available = False
            self.error_message = f"Tray registration failed: {exc}"
            return False

    def _register_with_watcher(self, service_name: str) -> bool:
        if self._bus is None:
            return False

        reply = self._bus.call_sync(
            Message(
                destination=WATCHER_SERVICE,
                path=WATCHER_PATH,
                interface=WATCHER_IFACE,
                member="RegisterStatusNotifierItem",
                signature="s",
                body=[service_name],
            )
        )
        return reply is not None and reply.message_type == MessageType.METHOD_RETURN

    def set_active(self, active: bool) -> None:
        if self._item is None:
            return
        self._item.set_status("Active" if active else "Passive")

    def shutdown(self) -> None:
        if self._bus is not None:
            try:
                self._bus.disconnect()
            except Exception:
                pass
        self._bus = None
        self._item = None
