"""Exact selection on the original calibration schema and coordinate ranks."""

from fractions import Fraction as Q

from silisense.autotuner import HoloSphereKernelConfig

from .common import exact


def _score(rows):
    if not 2 <= len(rows) <= 32:
        raise ValueError("expected 2 to 32 configurations")
    tokens = rows[0][0]
    if tokens.denominator != 1 or not 0 < tokens <= 2**31 - 1:
        raise ValueError("invalid work count")
    floor = min(row[2] for row in rows)
    if floor <= 0:
        raise ValueError("positive EDP required")
    scores = []
    for work, rate, edp, z3, z7, prec in rows:
        if work != tokens or rate <= 0 or not 0 <= prec <= 1:
            raise ValueError("mismatched work or invalid calibration")
        penalty = max(0, abs(z3) - 2) + max(0, z7 - 2)
        scores.append(edp / floor + Q(3, 20) * penalty + prec / 10)
    indices = range(len(rows))
    return (
        max(indices, key=lambda i: rows[i][1]),
        min(indices, key=lambda i: rows[i][2]),
        min(indices, key=scores.__getitem__),
        *scores,
    )


class ExactKernelAutotuner:
    """Use instead of the original selector with unrounded rational data.

    Audits of the three locked scalar objectives are separate from hard
    feasibility and Pareto selection in pareto.certify. Ties keep input order.
    """

    @staticmethod
    def select_winners(calibration_rows):
        names = ("cal_tok_per_s", "cal_edp", "z_a3", "z_a7", "a5_precursor_rate")
        rows, ids = [], []
        for row in calibration_rows:
            cfg = row["config"]
            if type(cfg) is not HoloSphereKernelConfig or cfg.config_id in ids:
                raise ValueError("expected distinct kernel configurations")
            for size in (cfg.micro_batch, cfg.grad_accum, cfg.seq_len):
                if type(size) is not int or size <= 0:
                    raise ValueError("invalid work dimensions")
            ids.append(cfg.config_id)
            rows.append((Q(cfg.effective_tokens_per_step()), *(exact(row[k]) for k in names)))
        speed, edp, composite, *scores = _score(rows)
        return {
            "Scalar-TokPerSec-Tuner": ids[speed],
            "Scalar-MeanWatt-EDP-Tuner": ids[edp],
            "SiliSense-Composite-Tuner": ids[composite],
            "scored_candidates": [
                dict(zip(names, row[1:]), config_id=name, composite_j=score)
                for row, name, score in zip(rows, ids, scores)
            ],
        }


def dominance_masks(points, transformed):
    """Check strictly increasing coordinate maps on their observed domains.

    Return bit i of mask j iff row i dominates row j (all costs minimized).
    Comparing dense ranks tests every tie as well as strict comparisons.
    """
    n = len(points)
    if not 1 <= n <= 32 or len(transformed) != n:
        raise ValueError("bad sample count")

    def ranks(rows):
        if any(len(row) != 4 for row in rows):
            raise ValueError("expected four costs")
        cols = []
        for col in zip(*rows):
            values = tuple(map(exact, col))
            order = {x: k for k, x in enumerate(sorted(set(values)))}
            cols.append(tuple(order[x] for x in values))
        return tuple(zip(*cols))

    original = ranks(points)
    if original != ranks(transformed):
        raise ValueError("order or tie changed")
    return tuple(
        sum(1 << i for i, a in enumerate(original)
            if a != b and all(x <= y for x, y in zip(a, b)))
        for b in original
    )


def evaluate(tag, raw):
    data = tuple(map(exact, raw))
    width = {"D": 8, "T": 6}[tag]
    if (not data or data[0].denominator != 1 or not 1 <= data[0] <= 32
            or len(data) != 1 + width * data[0]):
        raise ValueError("invalid selection record")
    if tag == "T":
        return _score([data[j:j+6] for j in range(1, len(data), 6)])
    rows = [data[j:j+4] for j in range(1, len(data), 4)]
    n = len(rows) // 2
    return dominance_masks(rows[:n], rows[n:])


def fixtures():
    # Both legacy display precision and binary64 erase these differences.
    eps = Q(1, 2**60)
    yield "T", (2, 128, 4, 1+eps, 0, 0, 0, 128, 4+eps, 1, 0, 0, 0)
    yield "T", (
        4, 512, 30, 3, -4, 4, 1, 512, 20, 2, -6, -4, Q(1, 2),
        512, 10, Q(5, 2), 1, 2, 0, 512, 10, Q(5, 2), 1, 2, 0,
    )
    points = ((1, 5, 0, 7), (3, 4, 0, 7), (5, 1, 0, 7),
              (3, 4, eps, 7), (3, 4, 0, 7), (5, 5, 0, 9))
    image = tuple((e**3, Q(t, 3), 1+loss, -Q(1, tail))
                  for e, t, loss, tail in points)
    yield "D", (len(points), *(x for row in points + image for x in row))
