"""Analytic and independent corner checks for the discrete rail proof."""

import unittest
from fractions import Fraction as Q
from itertools import product

from exact_metrology.rails import certify_rail, evaluate, fixtures


class ExactRails(unittest.TestCase):
    def setUp(self):
        self.delta = d = Q(1, 2**60)
        self.model = dict(
            a=((Q(1, 2), Q(3, 8)), (Q(1, 8), Q(1, 2))),
            b=(0, 1), d_lo=(0, 0), d_hi=(Q(1, 8), Q(1, 8)),
            cap=(1, 1), trip=(1, Q(5, 4)), metric=(1, 1),
            alpha=Q(1, 2), backup=0, state=(1 - d, 1 - d),
            request=Q(1, 4) + 3 * d,
        )

    def test_delayed_heat_and_binary64_alias(self):
        cert = certify_rail(**self.model)
        d = self.delta
        self.assertEqual(cert.dissipation, (Q(47, 64), -Q(1, 4), Q(39, 64), Q(1577, 4096)))
        self.assertEqual(cert.backup_lower, (0, 0))
        self.assertEqual(cert.backup_upper, (0, Q(1, 4)))
        self.assertEqual(cert.request_upper, (3 * d / 8, -23 * d / 8))
        self.assertEqual(cert.command, Q(1, 4) + d / 8)
        self.assertEqual(cert.chosen_upper, (3 * d / 8, 0))
        self.assertEqual(cert.greedy_first, (1 - 7 * d / 8, 1 + 19 * d / 8))
        self.assertGreater(min(cert.first_trip_margin), 0)
        self.assertEqual(cert.second_trip_margin[0], -29 * d / 64)
        self.assertEqual(cert.safe_second[0], 1 - 5 * d / 8)
        self.assertTrue(cert.delayed_trip and cert.hidden_trip)
        # Reproduce the naive binary64 controller, including the first
        # decision with zero apparent barrier slack instead of negative.
        t, p = map(float, self.model["state"])
        u = float(self.model["request"])
        t1 = 0.5 * t + 0.375 * p + 0.125
        p1 = 0.125 * t + 0.5 * p + u + 0.125
        self.assertEqual(1 - p1 - 0.5 * (1 - p), 0)
        self.assertEqual(0.5 * t1 + 0.375 * p1 + 0.125, 1)
        self.assertGreater(cert.greedy_second[0], 1)
        self.assertEqual(float(cert.greedy_second[0]), 1)

    def test_midpoint_and_action_regimes(self):
        cases = [evaluate(*record) for record in fixtures()]
        self.assertEqual([c[-2:] for c in cases], [(1, 1), (1, 1), (1, 0), (0, 0), (0, 0), (0, 0)])
        self.assertEqual(cases[1][17], 1 + Q(1, 2**53))
        self.assertEqual(float(cases[1][17]), 1)
        self.assertGreater(float(cases[2][17]), 1)
        self.assertLess(cases[3][24], 0)
        self.assertEqual(cases[4][10], Q(13, 32))
        self.assertEqual(cases[4][13:15], (0, Q(1, 16)))
        self.assertEqual(cases[5][10], Q(1, 8))

    def test_backup_and_maximal_action_on_grid(self):
        # Enumerate all disturbance corners for both actions at boundary
        # and interior states. Each affine slack must be nonnegative.
        for _, raw in fixtures():
            a, b = raw[:4], raw[4:6]
            cap, alpha, minimum = raw[10:12], raw[16], raw[17]
            for x in product(*((0, Q(c, 2), c) for c in cap)):
                cert = evaluate("R", (*raw[:18], *x, raw[-1]))
                command = cert[10]
                self.assertLessEqual(minimum, command)
                self.assertLessEqual(command, raw[-1])
                if command < raw[-1]:
                    self.assertTrue(any(b[i] > 0 and cert[13 + i] == 0 for i in (0, 1)))
                for u in (minimum, command):
                    for d in product(*zip(raw[6:8], raw[8:10])):
                        for i in (0, 1):
                            y = a[2 * i] * x[0] + a[2 * i + 1] * x[1] + b[i] * u + d[i]
                            self.assertGreaterEqual(y, (1 - alpha) * x[i])
                            self.assertGreaterEqual(cap[i] - y, (1 - alpha) * (cap[i] - x[i]))

    def test_failed_premises(self):
        for patch in (
            dict(alpha=True), dict(state=(0, 0.25)), dict(alpha=0),
            dict(alpha=2), dict(backup=1), dict(cap=(0, 1)), dict(trip=(1, 0)),
            dict(state=(1, 2)), dict(d_lo=(1, 1)), dict(b=(0, 0)), dict(b=(0, -1)),
            dict(metric=(0, 1)), dict(metric=(1, 40)), dict(metric=(1, 1000)),
            dict(a=((1, 1), (1, 1))), dict(a=((0, -1), (1, 0))),
        ):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                certify_rail(**(self.model | patch))
        # Both changes leave the current state feasible. One corner of
        # the box has no safe backup, so a pointwise test would mislead.
        for patch in (dict(d_hi=(Q(1, 4), Q(1, 8))), dict(d_lo=(0, -Q(1, 64)))):
            with self.subTest(patch=patch), self.assertRaisesRegex(ValueError, "backup"):
                certify_rail(**(self.model | patch | dict(state=(Q(1, 4), Q(1, 4)))))
        with self.assertRaises(ValueError):
            evaluate("R", (0,) * 20)
