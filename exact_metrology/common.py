"""Strict inputs for rational metrology."""

from fractions import Fraction


def exact(value: int | Fraction) -> Fraction:
    """Reject even exactly representable floats and bools at the boundary."""
    if type(value) not in (int, Fraction):
        raise ValueError("an integer or Fraction is required")
    return Fraction(value)
