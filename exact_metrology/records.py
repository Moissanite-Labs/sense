"""Deterministic proof stream, with no file or device access in the verifier."""

from fractions import Fraction
import re

from . import ordinal, pareto, rails, tuner
from .common import exact

_FAMILIES = {"P": pareto, "G": pareto, "T": tuner, "D": tuner,
             "R": rails, "M": ordinal, "A": ordinal}
_LIMIT = (1 << 127) - 1
_NUMBER = re.compile(rb"-?[0-9]{1,39}(?:/[0-9]{1,39})?")


def _token(x):
    v = exact(x)
    if abs(v.numerator) > _LIMIT or v.denominator > _LIMIT:
        raise ValueError("token exceeds signed magnitude limit")
    return str(v).encode("ascii")


def issue(tag, raw):
    """Create a canonical LF-terminated proof for an offline observation."""
    if tag not in _FAMILIES:
        raise ValueError("unknown record type")
    data = tuple(map(exact, raw))
    claims = _FAMILIES[tag].evaluate(tag, data)
    line = b" ".join((tag.encode("ascii"), *map(_token, data), b"|", *map(_token, claims))) + b"\n"
    if len(line) > 65536:
        raise ValueError("record too long")
    return line


def _read(token):
    if not _NUMBER.fullmatch(token):
        raise ValueError("bad rational")
    value = Fraction(token.decode("ascii"))
    if _token(value) != token:
        raise ValueError("noncanonical rational")
    return value


def verify(line: bytes) -> bool:
    """Recompute one entire certificate. Canonical claims must match bytewise."""
    if not isinstance(line, bytes) or len(line) > 65536 or not line.endswith(b"\n"):
        return False
    try:
        source, _ = line[:-1].split(b" | ")
        tag, *fields = source.split(b" ")
        return line == issue(tag.decode("ascii"), map(_read, fields))
    except (ValueError, ZeroDivisionError):
        return False


def corpus():
    """Representative cases in deterministic family order."""
    return b"".join(issue(*record) for module in (pareto, tuner, rails, ordinal)
                    for record in module.fixtures())
