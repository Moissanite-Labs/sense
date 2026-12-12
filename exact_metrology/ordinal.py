"""Finite order embeddings and an offline, data-free two-mode policy."""

from fractions import Fraction
from typing import NamedTuple, Sequence

from silisense.lenses import compute_op2_seam3_ordinal_hodge_curl

from .common import exact


class RankProof(NamedTuple):
    concordant: int
    tied: int
    rank_dot: int
    tau_b: Fraction
    rho: Fraction


def _midranks(values):
    """Twice the centered midranks. Tied observations occupy [start, stop)."""
    ordered = sorted(values)
    scores = {}
    ties = start = 0
    while start < len(ordered):
        stop = start + 1
        while stop < len(ordered) and ordered[stop] == ordered[start]:
            stop += 1
        scores[ordered[start]] = start + stop - len(ordered)
        ties += (stop - start) * (stop - start - 1) // 2
        start = stop
    return tuple(scores[x] for x in values), ties


def rank_certificate(before: Sequence[int | Fraction], after: Sequence[int | Fraction]) -> RankProof:
    """Certify an arbitrary increasing map on the observed support, including ties."""
    n = len(before)
    if n < 2 or n != len(after):
        raise ValueError("paired observations required")
    x, ties = _midranks(tuple(map(exact, before)))
    y, _ = _midranks(tuple(map(exact, after)))
    if x != y:
        raise ValueError("rescaling changes order or tie classes")
    # Equal rank vectors imply no discordance or unilateral ties. Both
    # correlation denominators therefore reduce to integers without roots.
    comparable = n * (n - 1) // 2 - ties
    if not comparable:
        raise ValueError("constant series has undefined rank correlations")
    # Count each strictly ordered pair once, in the increasing direction.
    concordant = sum(a < c and b < d for a, b in zip(x, y) for c, d in zip(x, y))
    dot = sum(a * b for a, b in zip(x, y))
    return RankProof(concordant, ties, dot, Fraction(concordant, comparable),
                     Fraction(dot, sum(a * a for a in x)))


def _op2(values):
    report = compute_op2_seam3_ordinal_hodge_curl(values)
    return (Fraction(report["phi_asym_exact_q"]), report["hvg_edges"],
            report["hvg_beta1"], Fraction(report["hvg_beta1_per_n_exact_q"]))


def monotone_certificate(before, after):
    """Check rank preservation and the exact outputs of the ordinal lens."""
    before, after = tuple(map(exact, before)), tuple(map(exact, after))
    proof = rank_certificate(before, after)
    if len(before) < 16:
        raise ValueError("ordinal lens requires at least 16 samples")
    observed = _op2(before)
    if observed != _op2(after):
        raise ValueError("ordinal lens mismatch")
    return (*proof, *observed)


_TELEMETRY, _SUMMARY, _CAMERA, _IR, _RAW, _OTHER, _GRANT, _REVOKE = range(8)
_ENDPOINTS = {"telemetry": _TELEMETRY, "summary": _SUMMARY, "camera": _CAMERA,
              "ir": _IR, "raw": _RAW}


class Airlock:
    """Decision model on trusted endpoint classes. Holds only two times.

    The token check models syntax, with no authority to open devices. Unknown
    classes are denied. A failed grant or clock reversal revokes the lease.
    """

    def __init__(self):
        self._last = Fraction(0)
        self._until = None

    def authorize(self, at, *, enabled: bool, window_s, token: str) -> bool:
        self._until = None
        text = token.strip() if type(token) is str else ""
        return self._step(at, _GRANT, exact(window_s), enabled is True,
                          text.isascii() and len(text) >= 8)

    def revoke(self, at) -> bool:
        return self._step(at, _REVOKE)

    def request(self, at, endpoint: str) -> bool:
        op = _ENDPOINTS.get(endpoint, _OTHER) if type(endpoint) is str else _OTHER
        return self._step(at, op)

    def _step(self, at, op, window=0, enabled=False, valid=False):
        try:
            at = exact(at)
        except ValueError:
            self._until = None
            raise
        if at < self._last:
            self._until = None
            return False
        self._last = at
        if self._until is not None and at > self._until:
            self._until = None
        if op == _REVOKE:
            self._until = None
            return True
        if op == _GRANT:
            ok = enabled and valid and 0 < window <= 300
            self._until = at + window if ok else None
            return ok
        return op == _TELEMETRY or (op == _SUMMARY and self._until is not None)


def evaluate(tag, raw):
    """M holds n, x[n], y[n]. A holds n and n symbolic events
    (time, operation, duration, enabled, valid credential syntax). Its
    public outputs are pairs (authorized mode active, operation accepted).
    """
    raw = tuple(map(exact, raw))
    if not raw or raw[0].denominator != 1 or not 1 <= raw[0] <= 64:
        raise ValueError("invalid record count")
    n = int(raw[0])
    if tag == "M" and len(raw) == 1 + 2 * n:
        return monotone_certificate(raw[1:n+1], raw[n+1:])
    if tag != "A" or len(raw) != 1 + 5 * n:
        raise ValueError("invalid policy or rank record")
    gate = Airlock()
    claims = []
    for i in range(1, len(raw), 5):
        at, op, duration, enabled, valid = raw[i:i+5]
        if at < 0 or op not in range(8) or enabled not in (0, 1) or valid not in (0, 1):
            raise ValueError("malformed symbolic event")
        if op != _GRANT and (duration or enabled or valid):
            raise ValueError("unexpected grant metadata")
        allowed = gate._step(at, op, duration, bool(enabled), bool(valid))
        claims.extend((int(gate._until is not None), int(allowed)))
    return tuple(claims)


def fixtures():
    q = Fraction
    x = (4, 1, 1, -3, 5, 2, -1, 2, 3, 2, 4, 3, 1, 3, 2, 0)
    yield "M", (len(x), *x, *(q(a**3 - 5, 7) for a in x))
    y = tuple(q((7 * i) % 17 - 8, 3) for i in range(17))
    yield "M", (len(y), *y, *(1 + a / 2**56 for a in y))

    def trace(*events):
        return "A", (len(events), *(v for event in events for v in event))

    def action(at, op):
        return at, op, 0, 0, 0

    yield trace(action(0, _TELEMETRY), action(0, _SUMMARY), action(0, _CAMERA),
                (1, _GRANT, 300, 1, 1), action(1, _TELEMETRY), action(2, _SUMMARY),
                action(2, _CAMERA), action(2, _IR), action(2, _RAW), action(2, _OTHER),
                action(301, _SUMMARY), action(301 + q(1, 2**60), _SUMMARY))
    yield trace((1, _GRANT, 10, 0, 1), (1, _GRANT, 10, 1, 0),
                (1, _GRANT, 0, 1, 1), (1, _GRANT, 301, 1, 1),
                (2, _GRANT, q(1, 2), 1, 1), action(1, _SUMMARY), action(2, _SUMMARY),
                (3, _GRANT, 2, 1, 1), action(3, _REVOKE), action(3, _SUMMARY))
