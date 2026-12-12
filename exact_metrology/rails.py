"""Robust box barriers for a coupled, positive two-state RC model.

Coordinates are normalized thermal rise and power, in that order. A larger
scalar command means less throttling. The backup is the minimum command.
"""
from dataclasses import dataclass
from fractions import Fraction as Q
from itertools import product

from .common import exact

Pair = tuple[Q, Q]


@dataclass(frozen=True)
class RailProof:
    # Entries 00, 01, 11 and determinant of P - A' P A
    dissipation: tuple[Q, Q, Q, Q]
    backup_lower: Pair
    backup_upper: Pair
    request_upper: Pair
    command: Q
    chosen_lower: Pair
    chosen_upper: Pair
    greedy_first: Pair
    greedy_second: Pair
    safe_first: Pair
    safe_second: Pair
    first_trip_margin: Pair
    second_trip_margin: Pair
    delayed_trip: bool
    hidden_trip: bool

    def claims(self) -> tuple[Q | int, ...]:
        return (
            *self.dissipation, *self.backup_lower, *self.backup_upper,
            *self.request_upper, self.command, *self.chosen_lower, *self.chosen_upper,
            *self.greedy_first, *self.greedy_second, *self.safe_first, *self.safe_second,
            *self.first_trip_margin, *self.second_trip_margin,
            int(self.delayed_trip), int(self.hidden_trip),
        )


def _pair(values) -> Pair:
    a, b = values
    return exact(a), exact(b)


def certify_rail(
    *, a: tuple[Pair, Pair], b: Pair, d_lo: Pair, d_hi: Pair,
    cap: Pair, trip: Pair, metric: Pair, alpha: Q, backup: Q,
    state: Pair, request: Q,
) -> RailProof:
    """Maximize the command in [backup, request] under all four barrier faces.

    For each face h in {x_i, cap_i - x_i} the required slack is
    h(Ax + Bu + d) - (1-alpha) h(x). The disturbance box is independent
    at each step. The Lyapunov test concerns the homogeneous dynamics.
    """
    row0, row1 = a
    a = _pair(row0), _pair(row1)
    b, d_lo, d_hi = _pair(b), _pair(d_lo), _pair(d_hi)
    cap, trip, metric, state = map(_pair, (cap, trip, metric, state))
    alpha, backup, request = map(exact, (alpha, backup, request))
    if not (0 < alpha <= 1 and 0 <= backup <= request):
        raise ValueError("bad contraction or command range")
    if min(*a[0], *a[1], *b) < 0 or not (a[0][1] > 0 and max(b) > 0):
        raise ValueError("expected coupled positive dynamics and a nonzero actuator")
    axes = range(2)
    for i in axes:
        if not (0 <= state[i] <= cap[i] <= trip[i] and cap[i] > 0
                and d_lo[i] <= d_hi[i] and metric[i] > 0):
            raise ValueError("invalid initial state, box or metric")

    def entry(i, j):
        return (metric[i] if i == j else 0) - sum(
            metric[k] * a[k][i] * a[k][j] for k in axes
        )

    m00, m01, m11 = entry(0, 0), entry(0, 1), entry(1, 1)
    det = m00 * m11 - m01 * m01
    if m00 <= 0 or det <= 0:
        raise ValueError("no strict quadratic dissipation in the supplied metric")

    def step(x, u, d):
        return tuple(sum(v * w for v, w in zip(row, x)) + gain * u + noise
                     for row, gain, noise in zip(a, b, d))

    keep = 1 - alpha

    def margins(x, u):
        low = tuple(y - keep * v for y, v in zip(step(x, u, d_lo), x))
        high = tuple(c - y - keep * (c - v)
                     for c, y, v in zip(cap, step(x, u, d_hi), x))
        return low, high

    # Each slack is affine. The extrema occur at box vertices, including
    # when a diagonal coefficient of A - (1-alpha)I changes sign.
    corners = product((0, cap[0]), (0, cap[1]))
    lower, upper = zip(*(margins(x, backup) for x in corners))
    lower_min = tuple(map(min, zip(*lower)))
    upper_min = tuple(map(min, zip(*upper)))
    if min(*lower_min, *upper_min) < 0:
        raise ValueError("backup fails a barrier somewhere in the box")

    # B >= 0 makes lower slacks nondecreasing and upper slacks nonincreasing.
    _, requested = margins(state, request)
    command = min([request] + [request + s / gain
                                for s, gain in zip(requested, b) if gain])
    chosen_lo, chosen_hi = margins(state, command)
    if command < backup or min(*chosen_lo, *chosen_hi) < 0:
        raise ValueError("unsafe command")

    # Positive dynamics make the all-high path attainable and worst case.
    # On step two even the smallest admissible command may be too late.
    first = step(state, request, d_hi)
    second = step(first, backup, d_hi)
    safe = step(state, command, d_hi)
    safe_next = step(safe, backup, d_hi)
    first_margin = tuple(t - v for t, v in zip(trip, first))
    second_margin = tuple(t - v for t, v in zip(trip, second))
    delayed = min(first_margin) >= 0 and min(second_margin) < 0
    # Under nearest-even binary64 the half-ULP midpoint above 1 rounds to 1.
    peak = max(v / t for v, t in zip(second, trip))
    hidden = delayed and 1 < peak <= 1 + Q(1, 2**53)
    return RailProof(
        (m00, m01, m11, det), lower_min, upper_min, requested,
        command, chosen_lo, chosen_hi, first, second, safe, safe_next,
        first_margin, second_margin, delayed, hidden,
    )


def evaluate(tag, raw):
    """Decode one record in model, bounds, metric, policy, state order."""
    if tag != "R" or len(raw) != 21:
        raise ValueError("bad rail record")
    return certify_rail(
        a=(raw[:2], raw[2:4]), b=raw[4:6], d_lo=raw[6:8], d_hi=raw[8:10],
        cap=raw[10:12], trip=raw[12:14], metric=raw[14:16],
        alpha=raw[16], backup=raw[17], state=raw[18:20], request=raw[20],
    ).claims()


def fixtures():
    half, eighth = Q(1, 2), Q(1, 8)
    delta = Q(1, 2**60)
    near = (
        half, 3 * eighth, eighth, half, 0, 1, 0, 0, eighth, eighth,
        1, 1, 1, Q(5, 4), 1, 1, half, 0, 1 - delta, 1 - delta,
    )
    # T₂ = 1 + (3/8)(request - 1/4) - 43δ/64. Probe the exact midpoint
    # above one, one increment beyond it, and an immediate power trip too.
    midpoint_request = Q(1, 4) + 2745 * delta / 8
    for u in (Q(1, 4) + 3 * delta, midpoint_request, midpoint_request + delta, 1):
        yield "R", (*near, u)
    # Signed disturbances, nonzero minimum input and a binding thermal face.
    yield "R", (
        3 * eighth, eighth, eighth, 3 * eighth, 1, 1, -Q(1, 32), -Q(1, 32),
        Q(1, 16), Q(1, 16), 1, 1, 1, 1, 2, 1, half, Q(3, 16), Q(1, 4), half, half,
    )
    # The requested action is already feasible.
    yield "R", (
        5 * eighth, eighth, eighth, half, half, 1, 0, 0, Q(1, 16), eighth,
        1, 2, 1, 2, 1, 1, Q(3, 4), 0, Q(1, 4), 1, eighth,
    )
