"""Exact comparisons of equal-work kernel runs. All four objectives are minimized."""

from dataclasses import dataclass
from fractions import Fraction
from typing import Sequence

from .common import exact

Number = int | Fraction
Row = Sequence[Number]


@dataclass(frozen=True)
class Support:
    """Weights w for w E + (1-w) T. The two active row indices certify each bound.

    An index of -1 denotes a simplex boundary. With both indices present,
    gap is the signed latency above their chord at the candidate's energy.
    """

    lower: Fraction
    upper: Fraction
    lower_by: int
    upper_by: int
    gap: Fraction

    @property
    def supported(self) -> bool:
        return self.lower <= self.upper


@dataclass(frozen=True)
class Point:
    cost: Fraction
    tail_margin: Fraction
    thermal_margin: Fraction
    dominators: int
    projected_dominators: int
    frontier: bool
    winner: bool
    support: Support | None


def _dominates(a, b):
    return a != b and all(x <= y for x, y in zip(a, b, strict=True))


def _interval(rows, i, eligible):
    e, t = rows[i][:2]
    lower, upper = Fraction(0), Fraction(1)
    right = left = -1
    for j in eligible:
        de, dt = e - rows[j][0], t - rows[j][1]
        # Intersect w (de - dt) <= -dt with [0,1].
        if de == dt:
            continue  # A strictly better parallel line already excluded this point.
        cut = -dt / (de - dt)
        if de < dt and cut > lower:
            lower, right = cut, j
        if de > dt and cut < upper:
            upper, left = cut, j
    gap = Fraction(0)
    if left >= 0 and right >= 0:
        el, tl = rows[left][:2]
        er, tr = rows[right][:2]
        gap = t - (tl + (tr - tl) * (e - el) / (er - el))
    return Support(lower, upper, right, left, gap)


def _bounded(value, maximum):
    val = exact(value)
    if val.denominator != 1 or not 1 <= val <= maximum:
        raise ValueError("expected bounded positive integer")
    return int(val)


def certify(rows: Sequence[Row], *, tail_cap: Number, thermal_cap: Number,
            k: Number = 1) -> tuple[Point, ...]:
    """Compare (energy_j, latency_s, accuracy_loss, tail_p99_s, peak_temperature).

    Bit j of dominators represents strict 4D dominance by row j before gating.
    projected_dominators uses only eligible competitors and the E,T projection.
    The frontier and all minimum E*T**k winners are computed after gating.
    Support is reported only for frontier rows also efficient in that projection.
    """
    k = _bounded(k, 8)
    n = _bounded(len(rows), 32)
    tail_cap, thermal_cap = exact(tail_cap), exact(thermal_cap)
    data = tuple(tuple(map(exact, row)) for row in rows)
    for e, t, loss, tail, _ in data:
        if min(e, t, tail, tail_cap) <= 0 or loss < 0:
            raise ValueError("invalid kernel measurements")
    margins = [(tail_cap - row[3], thermal_cap - row[4]) for row in data]
    eligible = [i for i, m in enumerate(margins) if min(m) >= 0]
    allowed = sum(1 << j for j in eligible)
    costs = [row[0] * row[1] ** k for row in data]
    least = min((costs[j] for j in eligible), default=None)
    results = []
    for i, row in enumerate(data):
        mask = sum(1 << j for j in range(n) if _dominates(data[j][:4], row[:4]))
        projected = sum(1 << j for j in eligible if _dominates(data[j][:2], row[:2]))
        front = i in eligible and not (mask & allowed)
        support = _interval(data, i, eligible) if front and not projected else None
        results.append(Point(costs[i], *margins[i], mask, projected, front,
                             front and costs[i] == least, support))
    return tuple(results)


@dataclass(frozen=True)
class Comparison:
    base_rate: Fraction
    candidate_rate: Fraction
    base_harmonic: Fraction
    candidate_harmonic: Fraction
    tail_margin: Fraction
    thermal_margin: Fraction
    rate_changes: tuple[Fraction, ...]

    @property
    def simpson(self) -> bool:
        return self.candidate_rate > self.base_rate and max(self.rate_changes) < 0

    @property
    def trap(self) -> bool:
        worse = self.candidate_harmonic > self.base_harmonic
        return self.candidate_rate > self.base_rate and (worse or min(self.tail_margin, self.thermal_margin) < 0)


def _aggregate(samples):
    total = 0
    rates, inverse_edp = [], []
    for count, e, t, tail, _ in samples:
        count = _bounded(count, 1_000_000)
        if min(e, t, tail) <= 0:
            raise ValueError("invalid measurements")
        total += count
        rates.append(count / t)
        inverse_edp.append(count / (e * t))
    return total, sum(rates) / total, total / sum(inverse_edp)


def compare(strata: Sequence[tuple[Row, Row]], *, tail_cap: Number, thermal_cap: Number) -> Comparison:
    """Compare two mixes of the same unit of work across paired strata.

    Each pair contains baseline and candidate (count, E, T, p99, peak temperature).
    Rates and reciprocal EDPs are weighted by counts within each arm.
    Hard constraints apply separately in every stratum.
    """
    if not 2 <= len(strata) <= 32:
        raise ValueError("expected 2 to 32 strata")
    base, candidate = zip(*strata, strict=True)
    base = tuple(tuple(map(exact, row)) for row in base)
    candidate = tuple(tuple(map(exact, row)) for row in candidate)
    n, br, bh = _aggregate(base)
    m, cr, ch = _aggregate(candidate)
    tail_cap, thermal_cap = exact(tail_cap), exact(thermal_cap)
    if n != m or any(row[3] > tail_cap or row[4] > thermal_cap for row in base):
        raise ValueError("expected equal work and an eligible baseline")
    changes = tuple(1 / c[2] - 1 / b[2] for b, c in zip(base, candidate, strict=True))
    return Comparison(br, cr, bh, ch, tail_cap - max(row[3] for row in candidate),
                      thermal_cap - max(row[4] for row in candidate), changes)


def evaluate(tag, raw):
    if tag == "P" and len(raw) >= 4 and len(raw) == 4 + _bounded(raw[0], 32) * 5:
        rows = [raw[i:i+5] for i in range(4, len(raw), 5)]
        out = []
        for p in certify(rows, k=raw[1], tail_cap=raw[2], thermal_cap=raw[3]):
            out.extend((p.cost, p.tail_margin, p.thermal_margin, p.dominators,
                        p.projected_dominators, int(p.frontier), int(p.winner)))
            s = p.support
            out.extend((-1, -1, -1, -1, 0) if s is None else
                       (s.lower, s.upper, s.lower_by, s.upper_by, s.gap))
        return tuple(out)
    if tag == "G" and len(raw) >= 3 and len(raw) == 3 + _bounded(raw[0], 32) * 10:
        pairs = [(raw[i:i+5], raw[i+5:i+10]) for i in range(3, len(raw), 10)]
        c = compare(pairs, tail_cap=raw[1], thermal_cap=raw[2])
        return (c.base_rate, c.candidate_rate, c.base_harmonic, c.candidate_harmonic,
                c.tail_margin, c.thermal_margin, int(c.simpson), int(c.trap), *c.rate_changes)
    raise ValueError("invalid kernel record")


def fixtures():
    yield "P", (8, 1, 6, 90,
                1, 5, 0, 5, 80,  3, 4, 0, 5, 80,  5, 1, 0, 5, 80,
                4, 4, 0, 5, 80,  3, 4, Fraction(1, 10), 5, 80,
                1, 1, Fraction(1, 5), 7, 70,  1, 1, Fraction(1, 4), 1, 91,
                1, 5, 0, 5, 80)
    yield "P", (4, 2, 5, 90, 1, 5, 0, 5, 90,  2, 2, 0, 5, 90,
                5, 1, 0, 5, 90,  3, 3, 0, 3, 90)
    near = 1 + Fraction(1, 2**60)
    yield "P", (4, 1, 1, 90, near, 1, 0, 1, 89,  1, 1, 0, 1, 88,
                1, 1, 0, 1, 88,  1, near, 0, near, 88)
    yield "G", (2, 10, 90, 1, 10, 1, 1, 80,  9, 10, 2, 2, 80,
                9, 1, 10, 10, 85,  1, 1, 20, 20, 95)
    yield "G", (2, 2, 90, 1, 1, 1, 1, 90,  1, 5, Fraction(1, 2), 1, 90,
                1, 1, 1, 1, 90,  1, 2, 2, 2, 90)
    yield "G", (2, 2, 90, 1, 1, 1, 1, 90,  1, 1, Fraction(1, 2), 3, 90,
                1, 1, 1, 1, 90,  1, 1, Fraction(1, 2), 1, 90)
    yield "P", (4, 3, 5, 90, 1, 5, 0, 5, 90,  3, 3, 0, 5, 90,
                5, 1, 0, 5, 90,  1, 1, 0, 1, 91)
    yield "G", (2, 1, 90, 1, 1, 1, 1, 90,  1, 2, Fraction(1, 2), 1, 90,
                1, 1, 1, 1, 90,  1, 2, Fraction(1, 2), 1, 90)
