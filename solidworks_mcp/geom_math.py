"""
Small vector and transform helpers shared by the modules that do geometry (issue #10, phase 1).

Modules import these under their old local names (_dot, _unit, _cross, _norm, _xf_apply,
_xf_dir). partdrawing.py keeps its own _dot/_cross/_norm: they return tuples, take only the first
three components and its _norm returns a unit vector, so swapping them would change behaviour.
"""

import math
from typing import List, Sequence


def dot(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def norm(a: Sequence[float]) -> float:
    """Length of a vector."""
    return math.sqrt(dot(a, a))


def unit(a: Sequence[float]) -> List[float]:
    """a scaled to length 1 (a zero vector comes back unchanged)."""
    n = norm(a) or 1.0
    return [x / n for x in a]


def cross(a: Sequence[float], b: Sequence[float]) -> List[float]:
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def xf_apply(a: Sequence[float], p: Sequence[float]) -> List[float]:
    """Apply a SolidWorks MathTransform ArrayData (9 rotation, 3 translation, 1 scale) to a point."""
    R, T, s = a[:9], a[9:12], a[12]
    return [s * (p[0] * R[c] + p[1] * R[3 + c] + p[2] * R[6 + c]) + T[c] for c in range(3)]


def xf_dir(a: Sequence[float], d: Sequence[float]) -> List[float]:
    """Rotate a direction by a MathTransform ArrayData (no translation or scale)."""
    R = a[:9]
    return [d[0] * R[c] + d[1] * R[3 + c] + d[2] * R[6 + c] for c in range(3)]
