"""Builds the display ICC profile that carries our adjustments to KWin."""
from __future__ import annotations

import struct

from .color import NEUTRAL_TOLERANCE, RGB_TO_XYZ, XYZ_TO_RGB, Matrix, matmul, rgb_curves, saturation_matrix
from .models import RGBValues

CURVE_SIZE = 256
D50_WHITE = (0.9642, 1.0, 0.8249)
# Bradford adaptation from D65 to the ICC D50 connection space.
CHAD_D65_TO_D50: Matrix = (
    (1.0478112, 0.0228866, -0.0501270),
    (0.0295424, 0.9904844, -0.0170491),
    (-0.0092345, 0.0150436, 0.7521316),
)


def _fixed(*numbers: float) -> bytes:
    """Encode numbers as big-endian s15Fixed16."""
    return struct.pack(f">{len(numbers)}i", *(int(round(number * 65536.0)) for number in numbers))


def _tag(signature: bytes, payload: bytes) -> bytes:
    return signature + b"\x00" * 4 + payload


def _curve_tag() -> bytes:
    values = [int(round((index / (CURVE_SIZE - 1)) ** 2.2 * 65535.0)) for index in range(CURVE_SIZE)]
    return _tag(b"curv", struct.pack(f">I{CURVE_SIZE}H", CURVE_SIZE, *values))


def _vcgt_tag(values: RGBValues) -> bytes:
    # Table type, 3 channels, CURVE_SIZE entries, 2 bytes per entry.
    header = struct.pack(">IHHH", 0, 3, CURVE_SIZE, 2)
    curves = rgb_curves(CURVE_SIZE, values)
    return _tag(b"vcgt", header + b"".join(struct.pack(f">{CURVE_SIZE}H", *curve) for curve in curves))


def _mhc2_tag(saturation: float) -> bytes:
    # Microsoft MHC2 layout: 36 byte header, then a 3x4 XYZ-to-XYZ matrix.
    # The LUT size is 0, so the per-channel curves still come from vcgt.
    matrix = matmul(matmul(RGB_TO_XYZ, saturation_matrix(saturation)), XYZ_TO_RGB)
    header = struct.pack(">IiiIIII", 0, 0, 0, 36, 0, 0, 0)
    return _tag(b"MHC2", header + b"".join(_fixed(*row, 0.0) for row in matrix))


def build_icc_profile(values: RGBValues) -> bytes:
    curve = _curve_tag()
    tags = {
        b"rXYZ": _tag(b"XYZ ", _fixed(0.4361, 0.2225, 0.0139)),
        b"gXYZ": _tag(b"XYZ ", _fixed(0.3851, 0.7169, 0.0971)),
        b"bXYZ": _tag(b"XYZ ", _fixed(0.1431, 0.0606, 0.7141)),
        b"wtpt": _tag(b"XYZ ", _fixed(*D50_WHITE)),
        b"rTRC": curve,
        b"gTRC": curve,
        b"bTRC": curve,
        b"vcgt": _vcgt_tag(values),
        b"chad": _tag(b"sf32", _fixed(*(value for row in CHAD_D65_TO_D50 for value in row))),
    }
    if abs(values.saturation - 1.0) >= NEUTRAL_TOLERANCE:
        tags[b"MHC2"] = _mhc2_tag(values.saturation)

    header = bytearray(128)
    header[4:8] = b"pyRG"
    header[8:12] = struct.pack(">I", 0x02100000)
    header[12:24] = b"mntrRGB XYZ "
    header[36:40] = b"acsp"
    header[68:80] = _fixed(*D50_WHITE)
    header[80:84] = b"pyRG"

    data_start = len(header) + 4 + len(tags) * 12
    table = bytearray(struct.pack(">I", len(tags)))
    data = bytearray()
    for signature, blob in tags.items():
        table += struct.pack(">4sII", signature, data_start + len(data), len(blob))
        data += blob + b"\x00" * (-len(blob) % 4)

    header[0:4] = struct.pack(">I", data_start + len(data))
    return bytes(header + table + data)
