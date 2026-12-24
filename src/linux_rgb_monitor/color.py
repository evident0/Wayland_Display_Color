"""Pure color math shared by every backend."""
from __future__ import annotations

from .models import RGBValues

Matrix = tuple[tuple[float, float, float], ...]

# Linear BT.709 RGB (D65) to XYZ; the middle row is the luminance weighting.
RGB_TO_XYZ: Matrix = (
    (0.4123908, 0.3575843, 0.1804808),
    (0.2126390, 0.7151687, 0.0721923),
    (0.0193308, 0.1191948, 0.9505322),
)
XYZ_TO_RGB: Matrix = (
    (3.2409699, -1.5373832, -0.4986108),
    (-0.9692436, 1.8759675, 0.0415551),
    (0.0556301, -0.2039770, 1.0569715),
)
NEUTRAL_TOLERANCE = 0.0005


def clamp(value: float, minimum: float = 0.0, maximum: float = 1.0) -> float:
    return max(minimum, min(maximum, value))


def matmul(left: Matrix, right: Matrix) -> Matrix:
    return tuple(
        tuple(sum(left[row][k] * right[k][col] for k in range(3)) for col in range(3)) for row in range(3)
    )


def is_neutral(values: RGBValues) -> bool:
    return all(
        abs(value - 1.0) < NEUTRAL_TOLERANCE
        for value in (values.red, values.green, values.blue, values.contrast, values.gamma, values.saturation)
    )


def tone_curve(value: float, contrast: float, gamma: float) -> float:
    """Apply gamma, then linear contrast around the midpoint."""
    return clamp(0.5 + (clamp(value) ** (1.0 / gamma) - 0.5) * contrast)


def channel_curve(size: int, multiplier: float, contrast: float, gamma: float) -> list[int]:
    """Build a 16-bit lookup table for one channel."""
    last = max(1, size - 1)
    return [
        int(clamp(round(tone_curve(index / last, contrast, gamma) * 65535.0 * multiplier), 0, 65535))
        for index in range(size)
    ]


def rgb_curves(size: int, values: RGBValues) -> tuple[list[int], list[int], list[int]]:
    red, green, blue = (
        channel_curve(size, multiplier, values.contrast, values.gamma)
        for multiplier in (values.red, values.green, values.blue)
    )
    return red, green, blue


def saturation_matrix(saturation: float) -> Matrix:
    """Linear-light RGB matrix that moves colors to/from gray at constant luminance."""
    luma = RGB_TO_XYZ[1]
    return tuple(
        tuple((1.0 - saturation) * luma[col] + (saturation if row == col else 0.0) for col in range(3))
        for row in range(3)
    )
