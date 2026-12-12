"""Synthetic equal-work comparisons, including ties and strict reversals."""

import unittest
from fractions import Fraction as Q
from itertools import product

from exact_metrology.pareto import Support, certify, compare, evaluate, fixtures


class ParetoTests(unittest.TestCase):
    def test_support_interval_and_chord(self):
        for middle, expected in (
            ((2, 2), Support(Q(1, 4), Q(3, 4), 2, 0, -2)),
            ((3, 3), Support(Q(1, 2), Q(1, 2), 2, 0, 0)),
            ((3, 4), Support(Q(3, 5), Q(1, 3), 2, 0, 1)),
        ):
            pairs = [(1, 5), middle, (5, 1)]
            rows = [(e, t, 0, 5, 90) for e, t in pairs]
            frontier = certify(rows, tail_cap=5, thermal_cap=90)
            self.assertTrue(all(p.frontier for p in frontier))
            self.assertEqual(frontier[1].support, expected)
            self.assertEqual(frontier[1].support.supported, expected.gap <= 0)
            for w in (0, Q(1, 2), 1, expected.lower, expected.upper):
                costs = [w * e + (1 - w) * t for e, t in pairs]
                for p, value in zip(frontier, costs, strict=True):
                    self.assertEqual(p.support.lower <= w <= p.support.upper, value == min(costs))

    def test_all_four_axes_and_rescaling(self):
        rows = [(*p, 80) for p in product((1, 2), (2, 3), (0, Q(1, 8)), (3, 4))]
        transformed = [(e**3, t + 1, loss * 9, tail**2, temp) for e, t, loss, tail, temp in rows]
        points = certify(rows, tail_cap=4, thermal_cap=80)
        moved = certify(transformed, tail_cap=16, thermal_cap=80)
        self.assertTrue(points[0].winner)
        for i, p in enumerate(points):
            # On a binary cube the strict dominators are the proper bit subsets.
            expected = sum(1 << j for j in range(i) if (j & i) == j)
            self.assertEqual(p.dominators, expected)
            self.assertEqual(moved[i].dominators, expected)
            self.assertEqual(p.frontier, i == 0)
        self.assertFalse(points[1].winner)  # An EDP tie with strictly worse tail.

    def test_eligibility_and_projection(self):
        rows = [(1, 1, 0, 1, 91), (1, 2, 1, 3, 90), (2, 2, 0, 3, 90)]
        blocked, best, tradeoff = certify(rows, k=2, tail_cap=3, thermal_cap=90)
        self.assertEqual((blocked.thermal_margin, blocked.winner), (-1, False))
        self.assertEqual((best.dominators, best.winner, best.cost), (1, True, 4))
        self.assertTrue(tradeoff.frontier)
        self.assertEqual(tradeoff.projected_dominators, 2)
        self.assertIsNone(tradeoff.support)
        self.assertFalse(any(p.winner for p in certify(rows, tail_cap=1, thermal_cap=90)))

    def test_sub_ulp_and_duplicate(self):
        near = 1 + Q(1, 2**60)
        rows = [(e, 1, 0, 1, 1) for e in (near, 1, 1)]
        self.assertEqual(float(near), 1)
        points = certify(rows, tail_cap=1, thermal_cap=1)
        self.assertEqual(points[0].dominators, 6)
        self.assertEqual([p.winner for p in points], [False, True, True])
        self.assertEqual(points[1], points[2])

    def test_strict_domain(self):
        for row in ((True, 1, 0, 1, 0), (1, 1.0, 0, 1, 0), (1, 1, -1, 1, 0),
                    (0, 1, 0, 1, 0), (1, 1, 0, 0, 0), (1, 1, 0, 1)):
            with self.assertRaises(ValueError):
                certify([row], tail_cap=1, thermal_cap=1)
        for k in (0, Q(3, 2), 9):
            with self.assertRaises(ValueError):
                certify([(1, 1, 0, 1, 0)], k=k, tail_cap=1, thermal_cap=1)
        for tag, raw in fixtures():
            self.assertTrue(evaluate(tag, raw))
            for broken in (raw[:-1], (*raw, 0), (Q(3, 2), *raw[1:])):
                with self.assertRaises(ValueError):
                    evaluate(tag, broken)


class AggregationTests(unittest.TestCase):
    def test_mix_reversal(self):
        result = compare([((1, 10, 1, 1, 80), (9, 10, 2, 2, 80)),
                          ((9, 1, 10, 10, 85), (1, 1, 20, 20, 95))],
                         tail_cap=10, thermal_cap=90)
        self.assertEqual((result.base_rate, result.candidate_rate), (Q(19, 100), Q(91, 200)))
        self.assertEqual(result.rate_changes, (Q(-1, 2), Q(-1, 20)))
        self.assertEqual((result.base_harmonic, result.candidate_harmonic), (10, 20))
        self.assertEqual((result.tail_margin, result.thermal_margin), (-10, -5))
        self.assertTrue(result.simpson and result.trap)

    def test_separate_gates_and_ties(self):
        base = (1, 1, 1, 1, 90)
        for energy, tail, temp, trap in ((2, 1, 90, False), (3, 1, 90, True),
                                         (1, 2, 90, True), (1, 1, 91, True)):
            row = (1, energy, Q(1, 2), tail, temp)
            result = compare([(base, row)] * 2, tail_cap=1, thermal_cap=90)
            self.assertEqual(result.trap, trap)
            self.assertFalse(result.simpson)
        for bad in ((2, 1, 1, 1, 90), (Q(1, 2), 1, 1, 1, 90), (1, 1, 0, 1, 90)):
            with self.assertRaises(ValueError):
                compare([(base, bad)] * 2, tail_cap=1, thermal_cap=90)
        with self.assertRaises(ValueError):
            compare([(base, base)] * 2, tail_cap=1, thermal_cap=89)
