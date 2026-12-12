"""Selection regressions and whole-record bindings."""

from fractions import Fraction as Q
from pathlib import Path
import unittest

from exact_metrology import tuner
from exact_metrology.pareto import certify
from exact_metrology.records import corpus, issue, verify
from silisense.autotuner import HoloSphereKernelConfig, SiliSenseKernelAutotuner


class ExactSelectionTests(unittest.TestCase):
    @staticmethod
    def row(name, rate, edp, batch=1):
        cfg = HoloSphereKernelConfig(name, 32, 4, batch, 1, 128, 0)
        return dict(config=cfg, cal_tok_per_s=rate, cal_edp=edp,
                    z_a3=0, z_a7=0, a5_precursor_rate=0)

    def test_rounding_and_first_tie(self):
        for gap in (Q(1, 10**7), Q(1, 2**60)):
            rows = [self.row("earlier", 4, 1 + gap), self.row("better", 4 + gap, 1),
                    self.row("tie", 4 + gap, 1)]
            legacy = SiliSenseKernelAutotuner().select_winners(rows)
            new = tuner.ExactKernelAutotuner.select_winners(rows)
            for key in legacy:
                if key != "scored_candidates":
                    self.assertEqual(legacy[key], "earlier")
                    self.assertEqual(new[key], "better")
            self.assertEqual(new["scored_candidates"][0]["composite_j"], 1 + gap)
        tag, raw = next(tuner.fixtures())
        self.assertEqual(tuner.evaluate(tag, raw), (1, 1, 1, 1 + Q(1, 2**60), 1))

    def test_locked_scores_and_invalid_work(self):
        a = self.row("a", 4, 1)
        b = self.row("b", 2, 2)
        a.update(z_a3=-4, z_a7=5, a5_precursor_rate=Q(1, 2))
        result = tuner.ExactKernelAutotuner.select_winners([a, b])
        self.assertEqual(result["scored_candidates"][0]["composite_j"], Q(9, 5))
        for other in (a, b | dict(z_a7=2.0), b | dict(a5_precursor_rate=True),
                      b | dict(cal_edp=0), self.row("c", 2, 1, 2), self.row("d", 2, 1, 1.0)):
            with self.assertRaises(ValueError):
                tuner.ExactKernelAutotuner.select_winners([a, other])

    def test_independent_coordinate_maps(self):
        tag, raw = list(tuner.fixtures())[-1]
        masks = tuner.evaluate(tag, raw)
        self.assertEqual(masks, (0, 0, 0, 18, 0, 23))
        points = [(*raw[i:i+4], 0) for i in range(1, 25, 4)]
        direct = certify(points, tail_cap=9, thermal_cap=0)
        self.assertEqual(tuple(p.dominators for p in direct), masks)
        # Distort a tie in loss between two otherwise incomparable points.
        with self.assertRaises(ValueError):
            tuner.evaluate(tag, (*raw[:27], 2, *raw[28:]))


class RecordTests(unittest.TestCase):
    def test_shared_evidence(self):
        expected = Path(__file__).with_name("certificates.q").read_bytes()
        self.assertEqual(corpus(), expected)
        records = expected.splitlines(keepends=True)
        self.assertEqual(set(line[:1] for line in records),
                         {b"P", b"G", b"T", b"D", b"R", b"M", b"A"})
        for line in records:
            self.assertTrue(verify(line))
            self.assertFalse(verify(line[:-1]))
            self.assertFalse(verify(line[:-1] + b" 0\n"))
            self.assertFalse(verify(line + line))
            self.assertFalse(verify(line.replace(b" | ", b" 0 | ")))

    def test_no_alternate_encodings(self):
        valid = issue("A", (1, 0, 0, 0, 0, 0))
        self.assertEqual(valid, b"A 1 0 0 0 0 0 | 0 1\n")
        for bad in (b"01", b"1.", b"+1", b"1/1", b"2/2", b"1/0", b" 1", b"1\r",
                    b"1\x00", b"1\xff", b"-0", b"1" * 65536, b"1e0", b"1_0"):
            self.assertFalse(verify(valid.replace(b"1", bad, 1)))
        for bad in (b"", b"\n", b"x\n", b"T 1/6 0 | 1\n", b"Z | 0\n"):
            self.assertFalse(verify(bad))
        with self.assertRaises(ValueError):
            issue("A", (1, 2**127, 0, 0, 0, 0))
