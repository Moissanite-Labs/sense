"""Independent checks of ordinal and policy certificates on symbolic data."""

from fractions import Fraction as Q
from itertools import product
import unittest

from exact_metrology.ordinal import Airlock, evaluate, fixtures, monotone_certificate, rank_certificate
from silisense.airlock import AudioAuthorizationGate, validate_endpoint_path
from silisense.errors import SiliSensePermissionError


class OrderTests(unittest.TestCase):
    def test_all_small_weak_orders(self):
        traces = tuple(product(range(3), repeat=4))
        for x, y in product(traces, repeat=2):
            increasing = all((a < c) == (b < d) for a, b in zip(x, y) for c, d in zip(x, y))
            if increasing and len(set(x)) > 1:
                proof = rank_certificate(x, y)
                self.assertEqual((proof.tau_b, proof.rho), (1, 1))
                self.assertEqual(proof.concordant + proof.tied, 6)
            else:
                with self.assertRaises(ValueError):
                    rank_certificate(x, y)

    def test_order_op2_and_exact_ties(self):
        records = [evaluate(tag, row) for tag, row in fixtures() if tag == "M"]
        self.assertEqual(records, [
            (107, 13, 1322, 1, 1, Q(11, 13), 22, 7, Q(7, 16)),
            (136, 0, 1632, 1, 1, Q(11, 47), 26, 10, Q(10, 17)),
        ])
        x = tuple(range(16))
        # Arbitrary gap lengths. A strictly increasing sequence gives a path.
        y = tuple(Q(1, 17 - i) for i in x)
        self.assertEqual(monotone_certificate(x, y)[5:], (0, 15, 0, 0))
        with self.assertRaises(ValueError):
            monotone_certificate(x, y[:-1] + (y[-2],))
        for bad in (1.0, False, "1"):
            with self.assertRaises(ValueError):
                rank_certificate((0, bad), (0, 1))

    def test_malformed_records(self):
        for tag, raw in (("M", (1, 0, 1)), ("M", (16, 1)), ("A", (0,)),
                         ("A", (1, 0, 0, 1, 0, 0)), ("A", (1, 1, 9, 0, 0, 0)),
                         ("A", (1, 0, 6, 1, 2, 1)), ("A", (1, -1, 0, 0, 0, 0))):
            with self.assertRaises(ValueError):
                evaluate(tag, raw)


class PolicyTests(unittest.TestCase):
    def test_authorization_matches_existing_gate_on_integer_times(self):
        for enabled, duration, token in product((True, False), (0, 1, 300, 301),
                                                ("  abcdefgh  ", "abcdefg", "ábcdefgh")):
            policy = Airlock()
            now = 1
            try:
                gate = AudioAuthorizationGate.create(
                    enable_dmic_authorized=enabled, authorize_audio_window_sec=duration,
                    pi_authorization_token=token, clock_fn=lambda: now)
            except SiliSensePermissionError:
                gate = None
            accepted = policy.authorize(now, enabled=enabled, window_s=duration, token=token)
            self.assertEqual(accepted, gate is not None)
            # Device-free URI checks against the original policy.
            for now in (1, 1 + duration, 2 + duration):
                for kind, uri in (("camera", "pipewire://camera"), ("ir", "ir_led://lamp"),
                                  ("summary", "alsa:hw:0,0")):
                    try:
                        validate_endpoint_path(uri, gate)
                    except SiliSensePermissionError:
                        permitted = False
                    else:
                        permitted = True
                    self.assertEqual(policy.request(now, kind), permitted)

    def test_default_deny_and_public_state(self):
        states = []
        for secret in ("demo_one", "second_example"):
            gate = Airlock()
            for active in (False, True):
                if active:
                    self.assertTrue(gate.authorize(0, enabled=True, window_s=7, token=secret))
                self.assertTrue(gate.request(0, "telemetry"))
                self.assertEqual(gate.request(0, "summary"), active)
                for label in ("camera", "ir", "raw", "telemetry/../summary", "grant", secret):
                    self.assertFalse(gate.request(0, label))
            states.append(vars(gate).copy())
            self.assertNotIn(secret, repr(states[-1]))
        self.assertEqual(states[0], states[1])

    def test_deadline_and_latched_revocation(self):
        gate = Airlock()
        grant = dict(enabled=True, token="example1", window_s=Q(1, 3))
        self.assertTrue(gate.authorize(0, **grant))
        self.assertTrue(gate.request(Q(1, 3), "summary"))
        self.assertFalse(gate.request(Q(1, 3) + Q(1, 2**60), "summary"))
        self.assertTrue(gate.authorize(1, **grant))
        self.assertFalse(gate.request(0, "summary"))
        self.assertFalse(gate.authorize(0, **grant))
        self.assertFalse(gate.request(1, "summary"))
        self.assertTrue(gate.authorize(1, **grant))
        self.assertTrue(gate.revoke(1))
        self.assertFalse(gate.request(1, "summary"))
        self.assertTrue(gate.authorize(1, **grant))
        self.assertFalse(gate.authorize(1, enabled=1, token="example1", window_s=1))
        self.assertFalse(gate.request(1, "summary"))
        self.assertTrue(gate.authorize(1, **grant))
        with self.assertRaises(ValueError):
            gate.request(1.0, "summary")
        self.assertFalse(gate.request(1, "summary"))
