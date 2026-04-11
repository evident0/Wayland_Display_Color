from __future__ import annotations

import enum

from pywayland.protocol.wayland import WlOutput
from pywayland.protocol_core import Argument, ArgumentType, Global, Interface, Proxy, Resource


class ZwlrGammaControlV1(Interface):
    name = "zwlr_gamma_control_v1"
    version = 1

    class error(enum.IntEnum):
        invalid_gamma = 1


class ZwlrGammaControlV1Proxy(Proxy[ZwlrGammaControlV1]):
    interface = ZwlrGammaControlV1

    @ZwlrGammaControlV1.request(Argument(ArgumentType.FileDescriptor))
    def set_gamma(self, fd: int) -> None:
        self._marshal(0, fd)

    @ZwlrGammaControlV1.request()
    def destroy(self) -> None:
        self._marshal(1)
        self._destroy()


class ZwlrGammaControlV1Resource(Resource):
    interface = ZwlrGammaControlV1

    @ZwlrGammaControlV1.event(Argument(ArgumentType.Uint))
    def gamma_size(self, size: int) -> None:
        self._post_event(0, size)

    @ZwlrGammaControlV1.event()
    def failed(self) -> None:
        self._post_event(1)


class ZwlrGammaControlV1Global(Global):
    interface = ZwlrGammaControlV1


ZwlrGammaControlV1._gen_c()
ZwlrGammaControlV1.proxy_class = ZwlrGammaControlV1Proxy
ZwlrGammaControlV1.resource_class = ZwlrGammaControlV1Resource
ZwlrGammaControlV1.global_class = ZwlrGammaControlV1Global


class ZwlrGammaControlManagerV1(Interface):
    name = "zwlr_gamma_control_manager_v1"
    version = 1


class ZwlrGammaControlManagerV1Proxy(Proxy[ZwlrGammaControlManagerV1]):
    interface = ZwlrGammaControlManagerV1

    @ZwlrGammaControlManagerV1.request(
        Argument(ArgumentType.NewId, interface=ZwlrGammaControlV1),
        Argument(ArgumentType.Object, interface=WlOutput),
    )
    def get_gamma_control(self, output: WlOutput) -> Proxy[ZwlrGammaControlV1]:
        obj = self._marshal_constructor(0, ZwlrGammaControlV1, output)
        return obj

    @ZwlrGammaControlManagerV1.request()
    def destroy(self) -> None:
        self._marshal(1)
        self._destroy()


class ZwlrGammaControlManagerV1Resource(Resource):
    interface = ZwlrGammaControlManagerV1


class ZwlrGammaControlManagerV1Global(Global):
    interface = ZwlrGammaControlManagerV1


ZwlrGammaControlManagerV1._gen_c()
ZwlrGammaControlManagerV1.proxy_class = ZwlrGammaControlManagerV1Proxy
ZwlrGammaControlManagerV1.resource_class = ZwlrGammaControlManagerV1Resource
ZwlrGammaControlManagerV1.global_class = ZwlrGammaControlManagerV1Global
