"""Unit & live hardware verification suite for m1max_sense_helper.

Zero bare asserts; runs offline on Linux in all three isolated Python modes
(`-I -B`, `-I -O -B`, `-I -B -W error`) and runs live hardware tests on macOS
when libm1max_sense.dylib is built.
"""

from __future__ import annotations

import ast
from fractions import Fraction
import math
from pathlib import Path
import struct
import sys
import time
import unittest

HELPER_DIR = Path(__file__).resolve().parent
if str(HELPER_DIR) not in sys.path:
    sys.path.insert(0, str(HELPER_DIR))

import m1max_sense as ms  # noqa: E402


class TestPureMathOffline(unittest.TestCase):
    """Portable pure-math tests (zero hardware dependency; run on Linux CI)."""

    def test_v018_group13_correction_and_guards(self) -> None:
        # Cold 128 MB DRAM stream: every 128 B line logs 1 Miss (beat 0) + 1 Hit (beat 1).
        self.assertEqual(ms.group13_slc_hit_rate(1000, 1000), 0.0)
        self.assertEqual(ms.group13_slc_hit_rate_exact(1000, 1000), Fraction(0, 1))
        # Perfect 100% SLC hit: 0 misses.
        self.assertEqual(ms.group13_slc_hit_rate(5000, 0), 1.0)
        self.assertEqual(ms.group13_slc_hit_rate_exact(5000, 0), Fraction(1, 1))
        # Empirical M1 Max Arm 7 point: naive 50.10% -> corrected 0.1869%.
        corr = ms.group13_slc_hit_rate(42_890_000, 42_730_000)
        self.assertIsNotNone(corr)
        if corr is not None:
            self.assertAlmostEqual(corr, 160_000 / 85_620_000, places=12)
        # Zero and negative guards.
        self.assertIsNone(ms.group13_slc_hit_rate(0, 0))
        self.assertIsNone(ms.group13_slc_hit_rate_exact(0, 0))
        self.assertIsNone(ms.group13_slc_hit_rate(-1, 10))
        self.assertIsNone(ms.group13_slc_hit_rate(10, -1))

    def test_v001_hid_f32_in_q16_decoder(self) -> None:
        # Bit-exact round-trip across representative SMC buck/LDO voltages.
        for v_true in (0.589737, 0.633697509765625, 0.856201171875, 1.80218505859375, 3.30279541015625):
            raw_u32 = struct.unpack("<I", struct.pack("<f", v_true))[0]
            # Signed Q16.16 reinterpretation of the float32 bit pattern.
            s32 = raw_u32 if raw_u32 < 0x80000000 else raw_u32 - 0x100000000
            q16_corrupted = s32 / 65536.0
            dec, was_f32, bits = ms.decode_hid_f32_in_q16(q16_corrupted)
            self.assertTrue(was_f32)
            self.assertEqual(bits, raw_u32)
            self.assertAlmostEqual(dec, v_true, places=6)

        # Non-SMC true Q16.16 rails pass through untouched.
        dec_plain, was_f32_plain, bits_plain = ms.decode_hid_f32_in_q16(3.3052)
        self.assertFalse(was_f32_plain)
        self.assertEqual(bits_plain, 0)
        self.assertAlmostEqual(dec_plain, 3.3052, places=9)

        # NaN / Inf guard.
        dec_nan, was_nan, _ = ms.decode_hid_f32_in_q16(math.nan)
        self.assertTrue(math.isnan(dec_nan))
        self.assertFalse(was_nan)

    def test_v011_sar12_q16_step_exact(self) -> None:
        self.assertEqual(ms.decode_sar12_q16_step(0, 1.5), 0.0)
        self.assertEqual(ms.decode_sar12_q16_step(4095, 1.5), 1.5)
        self.assertEqual(ms.decode_sar12_q16_step(4095, 5.0), 5.0)
        # Verify 1-LSB step is strictly 1.5 / 4095 (Q16 floored), not 1.5 / 4096.
        expected_code1 = math.floor((1.5 / 4095.0) * 65536.0) / 65536.0
        self.assertEqual(ms.decode_sar12_q16_step(1, 1.5), expected_code1)
        with self.assertRaises(ValueError):
            ms.decode_sar12_q16_step(4096, 1.5)

    def test_v020_gpu_energy_and_gpuph_p6(self) -> None:
        em = ms.gpu_energy_metrics(delta_nj=32_000_000_000, tokens=128, duration_s=1.0)
        self.assertAlmostEqual(em["gpu_avg_watts"], 32.0, places=9)
        self.assertAlmostEqual(em["gpu_mj_per_decode"], 250.0, places=9)
        self.assertAlmostEqual(em["gpu_tok_per_joule"], 4.0, places=9)
        self.assertEqual(em["gpu_mj_per_decode_exact"], "250")
        self.assertEqual(em["gpu_tok_per_joule_exact"], "4")

        # Locked P6 (>=85% duty, >=90% active in P6).
        p6_ok = ms.gpuph_p6_summary({"OFF": 500, "P5": 200, "P6": 9300})
        self.assertTrue(p6_ok["p6_locked"])
        self.assertAlmostEqual(p6_ok["active_duty"], 0.95, places=6)
        self.assertAlmostEqual(p6_ok["p6_active_fraction"], 9300 / 9500, places=6)

        # V009 synchronous-dispatch lockout (66% duty, locked at P1 388.8 MHz).
        p1_lock = ms.gpuph_p6_summary({"OFF": 3400, "P1": 6600})
        self.assertFalse(p1_lock["p6_locked"])
        self.assertAlmostEqual(p1_lock["weighted_mhz"], 388.8, places=4)

    def test_v011b_seqlock_rejects_torn_read(self) -> None:
        # Simulate a 1.000 Hz SMC latch firing between reading A1 and A2 on attempt 1,
        # then converging cleanly on attempt 2.
        a_seq = iter([(50.0, 0x42480000), (52.0, 0x42500000), (52.0, 0x42500000), (52.0, 0x42500000)])
        b_seq = iter([(60.996, 0x4273FBE7), (60.996, 0x4273FBE7)])
        res = ms.seqlock_bracket_pair(lambda: next(a_seq), lambda: next(b_seq), max_retries=4)
        self.assertTrue(res["ok"])
        self.assertEqual(res["retries"], 2)
        self.assertEqual(res["torn_reads"], 1)
        self.assertAlmostEqual(res["diff_b_minus_a"], 8.996, places=4)

    def test_hygiene_zero_bare_asserts_zero_path_leaks(self) -> None:
        home_mac = "/" + "Users/"
        home_unix = "/" + "home/"
        for p in sorted(HELPER_DIR.iterdir()):
            if not p.is_file():
                continue
            txt = p.read_text(encoding="utf-8")
            self.assertNotIn("\r\n", txt, f"CRLF in {p.name}")
            self.assertNotIn(home_mac, txt, f"macOS path leak in {p.name}")
            self.assertNotIn(home_unix, txt, f"Unix path leak in {p.name}")
            if p.suffix == ".py":
                tree = ast.parse(txt, filename=p.name)
                for node in ast.walk(tree):
                    self.assertNotIsInstance(node, ast.Assert, f"Bare assert in {p.name}")


@unittest.skipUnless(
    sys.platform == "darwin" and ms.find_native_library() is not None,
    "Live macOS hardware tests require darwin + compiled libm1max_sense.dylib",
)
class TestLiveMacOSHardware(unittest.TestCase):
    """Fast (<1.5s) read-only live telemetry checks on Apple Silicon."""

    def test_live_ioreport_measure_context(self) -> None:
        with ms.M1MaxSense() as sense:
            with sense.measure(tokens=16) as m:
                time.sleep(0.15)
            d = m.delta
            self.assertIsNotNone(d)
            if d is not None:
                self.assertGreater(d["duration_s"], 0.10)
                self.assertGreaterEqual(d["cpu_fabric_rd_bytes"], 0)
                self.assertGreaterEqual(d["gpu_energy_nj"], 0)
                self.assertGreater(d["gpuph_total_ticks"], 0)

    def test_live_smc_seqlock_tp00_tp01(self) -> None:
        with ms.M1MaxSense() as sense:
            diffs = []
            for _ in range(15):
                pair = sense.read_smc_pair_seqlock("Tp00", "Tp01")
                self.assertTrue(pair["ok"])
                diffs.append(pair["diff_b_minus_a"])
                time.sleep(0.004)
            # V011b: seqlock-guarded Tp01 - Tp00 must stay rigidly locked (< 0.005 C spread).
            self.assertLess(max(diffs) - min(diffs), 0.005)

    def test_live_hid_tdie0_and_vp0b_decode(self) -> None:
        with ms.M1MaxSense() as sense:
            td = sense.read_hid_tdie0()
            self.assertTrue(td["ok"])
            self.assertGreater(td["decoded_val"], 10.0)
            self.assertLess(td["decoded_val"], 120.0)

            rail = sense.read_hid_power_rail("VP0b")
            self.assertTrue(rail["ok"])
            self.assertTrue(rail["was_f32_in_q16"])
            self.assertGreater(rail["decoded_val"], 0.3)
            self.assertLess(rail["decoded_val"], 1.3)

            # Live V001 cross-check against direct AppleSMC VP0b float32.
            smc_vp0b, _ = sense.read_smc_f32("VP0b")
            self.assertLess(abs(rail["decoded_val"] - smc_vp0b), 0.35)


if __name__ == "__main__":
    unittest.main()
