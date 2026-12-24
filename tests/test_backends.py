"""Run with: PYTHONPATH=src python3 -m unittest discover -s tests"""
from __future__ import annotations

import json
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from linux_rgb_monitor import autostart, color, gnome_saturation
from linux_rgb_monitor.config_store import ConfigStore
from linux_rgb_monitor.icc_profile import build_icc_profile
from linux_rgb_monitor.models import OutputInfo, RGBValues
from linux_rgb_monitor.wayland_gamma import WaylandGammaController, _OutputState


class FakeKScreen:
    """Mimics kscreen-doctor: the profile source is absent from JSON and defaults to sRGB."""

    def __init__(self) -> None:
        self.path = ""
        self.source: str | None = "sRGB"
        self.extra: dict[str, object] = {}
        self.calls: list[tuple[str, ...]] = []

    def run(self, *args: str) -> str:
        self.calls.append(args)
        if args == ("-j",):
            return json.dumps({"outputs": [{"name": "eDP-1", "id": 1, "iccProfilePath": self.path, **self.extra}]})
        if args == ("-o",):
            out = "\x1b[01;32mOutput: \x1b[0;0m2 DP-1 uuid\n\tColor profile source: EDID\n"
            out += "\x1b[01;32mOutput: \x1b[0;0m1 eDP-1 uuid\n\t\tHDR color profile source: EDID\n"
            if self.source is not None:
                out += f"\x1b[01;33m\tColor profile source: \x1b[0;0m{self.source}\n"
            return out
        for arg in args:
            _, _, key, value = arg.split(".", 3)
            if key == "iccprofile":
                self.path = value
            elif key == "colorProfileSource" and self.source is not None:
                self.source = value
            else:
                raise AssertionError(f"unexpected argument {arg}")
        return ""


def read_tags(data: bytes) -> dict[bytes, bytes]:
    count = struct.unpack_from(">I", data, 128)[0]
    entries = [struct.unpack_from(">4sII", data, 132 + i * 12) for i in range(count)]
    return {sig: data[offset : offset + size] for sig, offset, size in entries}


class KdeBackendTest(unittest.TestCase):
    def setUp(self) -> None:
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        patcher = mock.patch.dict(os.environ, {"HOME": home.name})
        patcher.start()
        self.addCleanup(patcher.stop)

        self.kscreen = FakeKScreen()
        self.controller = WaylandGammaController()
        self.controller.kscreen._doctor = self.kscreen.run  # type: ignore[method-assign]
        self.controller.kscreen.supports_saturation = True
        self.controller._outputs[1] = _OutputState(info=OutputInfo("eDP-1", backend="icc"), output_proxy=None)

    def apply(self, **values: float) -> None:
        self.assertEqual(self.controller.apply("eDP-1", RGBValues(**values)), "")

    def test_apply_selects_icc_source_and_reset_restores(self) -> None:
        self.apply(red=0.9)
        self.assertEqual(self.kscreen.source, "ICC")
        self.assertTrue(Path(self.kscreen.path).is_file())
        self.apply()
        self.assertEqual((self.kscreen.path, self.kscreen.source), ("", "sRGB"))

    def test_leftover_path_with_srgb_source_is_repaired(self) -> None:
        self.kscreen.path = str(self.controller.kscreen._profile_dir() / "old.icc")
        self.apply(red=0.9)
        self.assertEqual(self.kscreen.source, "ICC")

    def test_user_profile_is_restored(self) -> None:
        own = self.home / "calibrated.v1.icc"
        own.touch()
        self.kscreen.path, self.kscreen.source = str(own), "ICC"
        self.apply()
        self.assertEqual(self.kscreen.path, str(own))
        self.apply(red=0.9)
        self.apply(red=0.8)
        self.apply()
        self.assertEqual((self.kscreen.path, self.kscreen.source), (str(own), "ICC"))

    def test_plasma_without_profile_source(self) -> None:
        self.kscreen.source = None
        self.apply(red=0.9)
        self.apply()
        self.assertEqual(self.kscreen.path, "")

    def test_hdr_is_reported(self) -> None:
        self.kscreen.extra = {"hdr": True}
        message = self.controller.apply("eDP-1", RGBValues(red=0.9))
        self.assertIn("HDR", message)

    def displayed(self, saturation: float, rgb: tuple[float, float, float]) -> list[float]:
        """Replay KWin's calibration step (wire.fromXYZ * MHC2 * toXYZ) on linear RGB."""
        tags = read_tags(build_icc_profile(RGBValues(saturation=saturation)))
        blob = tags[b"MHC2"]
        offset = struct.unpack_from(">I", blob, 20)[0]
        raw = [value / 65536.0 for value in struct.unpack_from(">12i", blob, offset)]
        matrix = tuple(tuple(raw[row * 4 : row * 4 + 3]) for row in range(3))
        total = color.matmul(color.matmul(color.XYZ_TO_RGB, matrix), color.RGB_TO_XYZ)
        return [sum(total[row][col] * rgb[col] for col in range(3)) for row in range(3)]

    def assertColor(self, actual: list[float], expected: list[float]) -> None:
        for left, right in zip(actual, expected):
            self.assertAlmostEqual(left, right, places=3)

    def test_saturation_mixes_channels(self) -> None:
        self.assertColor(self.displayed(0.0, (1.0, 0.0, 0.0)), [0.2126] * 3)
        self.assertColor(self.displayed(0.5, (0.0, 1.0, 0.0)), [0.3576, 0.8576, 0.3576])
        self.assertColor(self.displayed(1.5, (0.6, 0.4, 0.4)), [0.6787, 0.3787, 0.3787])
        for saturation in (0.0, 0.5, 1.5, 2.0):
            self.assertColor(self.displayed(saturation, (0.5, 0.5, 0.5)), [0.5] * 3)

    def test_neutral_saturation_has_no_matrix(self) -> None:
        self.assertNotIn(b"MHC2", read_tags(build_icc_profile(RGBValues(red=0.9))))

    def test_same_profile_is_not_applied_twice(self) -> None:
        self.apply(red=0.9)
        self.kscreen.calls.clear()
        self.apply(red=0.9)
        self.assertEqual(self.kscreen.calls, [("-j",), ("-o",)])

    def test_saturation_support_by_backend(self) -> None:
        self.assertEqual(self.controller.saturation_unavailable_reason("eDP-1"), "")
        self.assertEqual(self.controller.extension_action("eDP-1"), "")
        self.controller.kscreen.supports_saturation = False
        self.assertIn("6.6", self.controller.saturation_unavailable_reason("eDP-1"))
        self.controller._outputs[1].info.backend = "mutter"
        self.assertEqual(self.controller.extension_action("eDP-1"), "install")
        self.assertIn("extension", self.controller.saturation_unavailable_reason("eDP-1"))
        target = gnome_saturation.installed_dir()
        target.mkdir(parents=True)
        for source in gnome_saturation.SOURCE_DIR.iterdir():
            (target / source.name).write_bytes(source.read_bytes())
        self.assertEqual(self.controller.extension_action("eDP-1"), "")
        (target / "extension.js").write_text("old")
        self.assertEqual(self.controller.extension_action("eDP-1"), "update")
        self.controller.mutter.supports_saturation = True
        self.assertEqual(self.controller.saturation_unavailable_reason("eDP-1"), "")

    def test_config_survives_bad_content(self) -> None:
        path = self.home / "config.json"
        path.write_text('{"outputs": {"A": {"red": "x", "gamma": NaN, "blue": 0.5}, "B": 3}, "autostart": false}')
        config = ConfigStore(path)
        self.assertEqual(config.get_output_values("A"), RGBValues(blue=0.5))
        self.assertEqual(config.get_output_values("B"), RGBValues())
        config.set_output_values("B", RGBValues(saturation=9))
        self.assertEqual(ConfigStore(path).get_output_values("B"), RGBValues(saturation=2.0))

    def test_autostart_entry(self) -> None:
        self.assertFalse(autostart.is_enabled())
        autostart.set_enabled(True)
        self.assertIn("--apply", autostart._entry_path().read_text())
        autostart.set_enabled(False)
        self.assertFalse(autostart.is_enabled())


if __name__ == "__main__":
    unittest.main()
