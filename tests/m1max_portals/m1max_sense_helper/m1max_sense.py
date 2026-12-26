"""Reusable unprivileged Apple Silicon (M1 Max / T6000) telemetry module.

Provides two layers with zero external dependencies (pure Python 3 stdlib):
  1. Portable pure-math & exact-rational helpers (run offline on Linux/macOS):
     - V018 Group 13 64 B GPU beat SLC hit-rate correction: 1 - 2 * M_13 / (H_13 + M_13)
     - V001 IOHID 0xff08 evType=25 float32-in-Q16.16 bit decoder
     - V011 12-bit SAR ADC Q16 quantization grid helper (FS / 4095)
     - V020 GPU Energy (nJ -> mJ/decode, tok/J, W) & GPUPH P6 (1296 MHz) lock summary
     - V011b generic seqlock bracketing helper for non-atomic 1 Hz SMC reads
  2. Live macOS hardware bindings via ctypes (libm1max_sense.dylib):
     - V020 IOReport AMC Stats (GFX/ANE0/CPU fabric & DCS DRAM bytes, DSID Groups),
       GPU Energy (nJ), GPUPH P-states, and IOHID direct PMU tdie0 (~33 Hz) + power rails
     - V011b atomic seqlock AppleSMC pair reads (e.g. Tp00/Tp01, Tg04/Tg05)
     - Context manager `with M1MaxSense().measure(tokens=N) as m:` for drop-in benchmarking
"""

from __future__ import annotations

import argparse
import ctypes
from dataclasses import dataclass
from fractions import Fraction
import json
import math
import os
from pathlib import Path
import struct
import sys
import time
from typing import Any, Callable, Mapping, Sequence

# Verified M1 Max GPU voltage-states9 active frequencies (MHz) for GPUPH states P1..P6.
M1MAX_GPU_PSTATE_MHZ: dict[str, float] = {
    "OFF": 0.0,
    "P1": 388.8,
    "P2": 486.0,
    "P3": 648.0,
    "P4": 777.6,
    "P5": 972.0,
    "P6": 1296.0,
}

M1MAX_GPUPH_MAX_STATES = 16


# ---------- Portable Pure-Math Helpers (Offline-Safe, Linux & macOS) ----------


def group13_slc_hit_rate(hits: int, misses: int) -> float | None:
    """V018: Correct AGX GPU Group 13 64 B beat SLC hit rate: 1 - 2 * M_13 / (H_13 + M_13).

    Returns None when hits + misses <= 0 or either count is negative.
    """
    if hits < 0 or misses < 0:
        return None
    total = hits + misses
    if total <= 0:
        return None
    return 1.0 - (2.0 * misses) / float(total)


def group13_slc_hit_rate_exact(hits: int, misses: int) -> Fraction | None:
    """Exact rational form of V018 Group 13 SLC hit rate for exact-Q Pareto telemetry."""
    if hits < 0 or misses < 0:
        return None
    total = hits + misses
    if total <= 0:
        return None
    return Fraction(hits - misses, total)


def decode_hid_f32_in_q16(q16_val: float) -> tuple[float, bool, int]:
    """V001: Decode macOS 27.2.1 IOHID 0xff08 evType=25 float32-in-Q16.16 events.

    Returns (decoded_value, was_f32_in_q16, raw_u32_bits).
    SMC-backed rails pack raw IEEE-754 float32 bits into the Q16.16 slot (returning
    ~14880..16467); non-SMC rails with |val| <= 1000.0 are already true Q16.16 values.
    """
    if not math.isfinite(q16_val):
        return (math.nan, False, 0)
    if abs(q16_val) > 1000.0:
        scaled = q16_val * 65536.0
        if -2147483648.0 <= scaled <= 2147483647.0:
            s32 = int(round(scaled))
            u32 = s32 & 0xFFFFFFFF
            fval = struct.unpack("<f", struct.pack("<I", u32))[0]
            return (float(fval), True, u32)
    return (float(q16_val), False, 0)


def decode_sar12_q16_step(code: int, full_scale: float) -> float:
    """V011: Exact 12-bit SAR ADC Q16 quantization step: floor(code * FS / 4095 * 65536) / 65536."""
    if code < 0 or code > 4095:
        raise ValueError(f"12-bit SAR code out of range [0, 4095]: {code}")
    return math.floor((code * full_scale / 4095.0) * 65536.0) / 65536.0


def gpu_energy_metrics(
    delta_nj: int,
    tokens: int = 1,
    duration_s: float | None = None,
) -> dict[str, Any]:
    """V020: Convert GPU Energy nanojoules to mJ/decode, tok/J, avg W, and exact Fractions."""
    if delta_nj < 0:
        raise ValueError(f"delta_nj must be non-negative: {delta_nj}")
    if tokens <= 0:
        raise ValueError(f"tokens must be positive: {tokens}")
    mj_exact = Fraction(delta_nj, tokens * 1_000_000)
    tok_per_j_exact = Fraction(tokens * 1_000_000_000, delta_nj) if delta_nj > 0 else None
    avg_w = (delta_nj / 1e9) / duration_s if (duration_s is not None and duration_s > 0.0) else None
    return {
        "gpu_energy_nj": int(delta_nj),
        "tokens": int(tokens),
        "gpu_mj_per_decode": float(mj_exact),
        "gpu_tok_per_joule": float(tok_per_j_exact) if tok_per_j_exact is not None else None,
        "gpu_mj_per_decode_exact": str(mj_exact),
        "gpu_tok_per_joule_exact": str(tok_per_j_exact) if tok_per_j_exact is not None else None,
        "gpu_avg_watts": avg_w,
    }


def gpuph_p6_summary(
    state_ticks: Mapping[str, int],
    duty_threshold: float = 0.85,
    p6_threshold: float = 0.90,
) -> dict[str, Any]:
    """V009/V018: Summarize GPUPH 24 MHz residency ticks and confirm locked P6 (1296 MHz)."""
    off_ticks = int(state_ticks.get("OFF", 0)) + int(state_ticks.get("IDLE", 0)) + int(state_ticks.get("DOWN", 0))
    active_ticks = 0
    weighted_sum = 0.0
    p6_ticks = 0
    for name, raw_ticks in state_ticks.items():
        if name in ("OFF", "IDLE", "DOWN"):
            continue
        t = max(0, int(raw_ticks))
        active_ticks += t
        mhz = M1MAX_GPU_PSTATE_MHZ.get(name, 1296.0)
        weighted_sum += t * mhz
        if name == "P6":
            p6_ticks += t
    total_ticks = max(0, off_ticks) + active_ticks
    duty = (active_ticks / float(total_ticks)) if total_ticks > 0 else None
    p6_frac = (p6_ticks / float(active_ticks)) if active_ticks > 0 else None
    weighted_mhz = (weighted_sum / float(active_ticks)) if active_ticks > 0 else 0.0
    locked = (
        duty is not None
        and p6_frac is not None
        and duty >= duty_threshold
        and p6_frac >= p6_threshold
    )
    return {
        "total_ticks": total_ticks,
        "active_ticks": active_ticks,
        "p6_ticks": p6_ticks,
        "active_duty": duty,
        "p6_active_fraction": p6_frac,
        "weighted_mhz": weighted_mhz,
        "p6_locked": locked,
    }


def seqlock_bracket_pair(
    read_a: Callable[[], tuple[float, int]],
    read_b: Callable[[], tuple[float, int]],
    max_retries: int = 8,
) -> dict[str, Any]:
    """V011b: Generic atomic seqlock reader (A1 -> B -> A2; retries when raw A1 != A2)."""
    if max_retries <= 0:
        raise ValueError("max_retries must be positive")
    torn = 0
    for attempt in range(1, max_retries + 1):
        a1, bits_a1 = read_a()
        b, bits_b = read_b()
        a2, bits_a2 = read_a()
        if bits_a1 == bits_a2:
            return {
                "ok": True,
                "val_a": float(a1),
                "val_b": float(b),
                "diff_b_minus_a": float(b) - float(a1),
                "raw_a_bits": int(bits_a1),
                "raw_b_bits": int(bits_b),
                "retries": attempt,
                "torn_reads": torn,
            }
        torn += 1
    return {
        "ok": False,
        "val_a": math.nan,
        "val_b": math.nan,
        "diff_b_minus_a": math.nan,
        "raw_a_bits": 0,
        "raw_b_bits": 0,
        "retries": max_retries,
        "torn_reads": torn,
    }


# ---------- Ctypes Struct Definitions Matching m1max_sense.h ----------


class _CIorSnapshot(ctypes.Structure):
    _fields_ = [
        ("cntvct_ticks", ctypes.c_uint64),
        ("cntfrq_hz", ctypes.c_uint64),
        ("poll_ticks", ctypes.c_uint64),
        ("gfx_rd_bytes", ctypes.c_int64),
        ("gfx1_rd_bytes", ctypes.c_int64),
        ("gfx_wr_bytes", ctypes.c_int64),
        ("gfx1_wr_bytes", ctypes.c_int64),
        ("gfx_dcs_rd_bytes", ctypes.c_int64),
        ("gfx_dcs_wr_bytes", ctypes.c_int64),
        ("ane0_rd_bytes", ctypes.c_int64),
        ("ane0_wr_bytes", ctypes.c_int64),
        ("ane0_dcs_rd_bytes", ctypes.c_int64),
        ("ane0_dcs_wr_bytes", ctypes.c_int64),
        ("pcpu0_rd_bytes", ctypes.c_int64),
        ("pcpu0_wr_bytes", ctypes.c_int64),
        ("pcpu0_dcs_rd_bytes", ctypes.c_int64),
        ("pcpu0_dcs_wr_bytes", ctypes.c_int64),
        ("pcpu1_rd_bytes", ctypes.c_int64),
        ("pcpu1_wr_bytes", ctypes.c_int64),
        ("pcpu1_dcs_rd_bytes", ctypes.c_int64),
        ("pcpu1_dcs_wr_bytes", ctypes.c_int64),
        ("ecpu_rd_bytes", ctypes.c_int64),
        ("ecpu_wr_bytes", ctypes.c_int64),
        ("ecpu_dcs_rd_bytes", ctypes.c_int64),
        ("ecpu_dcs_wr_bytes", ctypes.c_int64),
        ("total_dcs_rd_bytes", ctypes.c_int64),
        ("total_dcs_wr_bytes", ctypes.c_int64),
        ("group0_hits", ctypes.c_int64),
        ("group0_misses", ctypes.c_int64),
        ("group11_hits", ctypes.c_int64),
        ("group11_misses", ctypes.c_int64),
        ("group13_hits", ctypes.c_int64),
        ("group13_misses", ctypes.c_int64),
        ("group16_hits", ctypes.c_int64),
        ("group16_misses", ctypes.c_int64),
        ("gpu_energy_nj", ctypes.c_int64),
        ("gpuph_off_ticks", ctypes.c_int64),
        ("gpuph_p_ticks", ctypes.c_int64 * M1MAX_GPUPH_MAX_STATES),
        ("gpuph_state_count", ctypes.c_int32),
        ("_pad0", ctypes.c_int32),
    ]


class _CIorDelta(ctypes.Structure):
    _fields_ = [
        ("duration_s", ctypes.c_double),
        ("gfx_fabric_rd_bytes", ctypes.c_int64),
        ("gfx_fabric_wr_bytes", ctypes.c_int64),
        ("gfx_dcs_rd_bytes", ctypes.c_int64),
        ("gfx_dcs_wr_bytes", ctypes.c_int64),
        ("ane0_fabric_rd_bytes", ctypes.c_int64),
        ("ane0_fabric_wr_bytes", ctypes.c_int64),
        ("ane0_dcs_rd_bytes", ctypes.c_int64),
        ("ane0_dcs_wr_bytes", ctypes.c_int64),
        ("cpu_fabric_rd_bytes", ctypes.c_int64),
        ("cpu_fabric_wr_bytes", ctypes.c_int64),
        ("cpu_dcs_rd_bytes", ctypes.c_int64),
        ("cpu_dcs_wr_bytes", ctypes.c_int64),
        ("total_dcs_rd_bytes", ctypes.c_int64),
        ("total_dcs_wr_bytes", ctypes.c_int64),
        ("group11_hits", ctypes.c_int64),
        ("group11_misses", ctypes.c_int64),
        ("group13_hits", ctypes.c_int64),
        ("group13_misses", ctypes.c_int64),
        ("group13_slc_hit_rate", ctypes.c_double),
        ("gfx_dcs_slc_hit_rate", ctypes.c_double),
        ("ane0_dcs_slc_hit_rate", ctypes.c_double),
        ("gpu_energy_nj", ctypes.c_int64),
        ("gpu_avg_watts", ctypes.c_double),
        ("gpu_mj_per_decode", ctypes.c_double),
        ("gpu_tok_per_joule", ctypes.c_double),
        ("gpuph_total_ticks", ctypes.c_int64),
        ("gpuph_active_ticks", ctypes.c_int64),
        ("gpuph_p6_ticks", ctypes.c_int64),
        ("gpuph_active_duty", ctypes.c_double),
        ("gpuph_p6_active_fraction", ctypes.c_double),
        ("gpuph_weighted_mhz", ctypes.c_double),
        ("gpuph_p6_locked", ctypes.c_int32),
        ("_pad0", ctypes.c_int32),
    ]


class _CSmcPair(ctypes.Structure):
    _fields_ = [
        ("val_a", ctypes.c_float),
        ("val_b", ctypes.c_float),
        ("diff_b_minus_a", ctypes.c_double),
        ("raw_a_bits", ctypes.c_uint32),
        ("raw_b_bits", ctypes.c_uint32),
        ("retries", ctypes.c_int32),
        ("torn_reads", ctypes.c_int32),
        ("ok", ctypes.c_int32),
        ("_pad0", ctypes.c_int32),
    ]


class _CHidSample(ctypes.Structure):
    _fields_ = [
        ("raw_event_val", ctypes.c_double),
        ("decoded_val", ctypes.c_double),
        ("raw_f32_bits", ctypes.c_uint32),
        ("was_f32_in_q16", ctypes.c_int32),
        ("ok", ctypes.c_int32),
        ("_pad0", ctypes.c_int32),
    ]


def _finite_or_none(v: float) -> float | None:
    return float(v) if math.isfinite(v) else None


def find_native_library(explicit_path: str | Path | None = None) -> Path | None:
    """Locate libm1max_sense.dylib via explicit arg, M1MAX_SENSE_LIB env, or relative paths."""
    candidates: list[Path] = []
    if explicit_path is not None:
        candidates.append(Path(explicit_path))
    env_path = os.environ.get("M1MAX_SENSE_LIB")
    if env_path:
        candidates.append(Path(env_path))
    here = Path(__file__).resolve().parent
    candidates.extend([
        here / "libm1max_sense.dylib",
        here / "build" / "libm1max_sense.dylib",
        here.parent / "bin" / "libm1max_sense.dylib",
    ])
    for path in candidates:
        if path.is_file():
            return path
    return None


@dataclass
class MeasureResult:
    """Populated on exit from `M1MaxSense.measure(...)`."""

    delta: dict[str, Any] | None = None


class _MeasureContext:
    def __init__(self, sense: M1MaxSense, tokens: int) -> None:
        self._sense = sense
        self._tokens = tokens
        self._before: _CIorSnapshot | None = None
        self.result = MeasureResult()

    def __enter__(self) -> MeasureResult:
        self._before = self._sense._snapshot_raw()
        return self.result

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        after = self._sense._snapshot_raw()
        if self._before is not None:
            self.result.delta = self._sense._delta_to_dict(self._before, after, self._tokens)


class M1MaxSense:
    """Live macOS unprivileged telemetry wrapper around libm1max_sense.dylib."""

    def __init__(self, lib_path: str | Path | None = None) -> None:
        resolved = find_native_library(lib_path)
        if resolved is None:
            raise FileNotFoundError(
                "libm1max_sense.dylib not found; build via Makefile or set M1MAX_SENSE_LIB"
            )
        self._lib_path = resolved
        self._lib = ctypes.CDLL(str(resolved))
        self._bind_prototypes()
        self._ctx = self._lib.m1max_sense_create()
        if not self._ctx:
            raise RuntimeError("m1max_sense_create() returned NULL")

    def _bind_prototypes(self) -> None:
        lib = self._lib
        lib.m1max_sense_create.argtypes = []
        lib.m1max_sense_create.restype = ctypes.c_void_p
        lib.m1max_sense_destroy.argtypes = [ctypes.c_void_p]
        lib.m1max_sense_destroy.restype = None
        lib.m1max_read_cntvct.argtypes = []
        lib.m1max_read_cntvct.restype = ctypes.c_uint64
        lib.m1max_read_cntfrq.argtypes = []
        lib.m1max_read_cntfrq.restype = ctypes.c_uint64
        lib.m1max_ior_snapshot.argtypes = [ctypes.c_void_p, ctypes.POINTER(_CIorSnapshot)]
        lib.m1max_ior_snapshot.restype = ctypes.c_int
        lib.m1max_ior_compute_delta.argtypes = [
            ctypes.POINTER(_CIorSnapshot),
            ctypes.POINTER(_CIorSnapshot),
            ctypes.c_int64,
            ctypes.POINTER(_CIorDelta),
        ]
        lib.m1max_ior_compute_delta.restype = ctypes.c_int
        lib.m1max_smc_read_f32.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_float),
            ctypes.POINTER(ctypes.c_uint32),
        ]
        lib.m1max_smc_read_f32.restype = ctypes.c_int
        lib.m1max_smc_read_pair_seqlock.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_int32,
            ctypes.POINTER(_CSmcPair),
        ]
        lib.m1max_smc_read_pair_seqlock.restype = ctypes.c_int
        lib.m1max_hid_read_tdie0.argtypes = [ctypes.c_void_p, ctypes.POINTER(_CHidSample)]
        lib.m1max_hid_read_tdie0.restype = ctypes.c_int
        lib.m1max_hid_read_power_rail.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.POINTER(_CHidSample),
        ]
        lib.m1max_hid_read_power_rail.restype = ctypes.c_int

    def close(self) -> None:
        if getattr(self, "_ctx", None):
            self._lib.m1max_sense_destroy(self._ctx)
            self._ctx = None

    def __enter__(self) -> M1MaxSense:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()

    def _snapshot_raw(self) -> _CIorSnapshot:
        snap = _CIorSnapshot()
        rc = self._lib.m1max_ior_snapshot(self._ctx, ctypes.byref(snap))
        if rc != 0:
            raise RuntimeError(f"m1max_ior_snapshot failed with rc={rc}")
        return snap

    def _delta_to_dict(self, before: _CIorSnapshot, after: _CIorSnapshot, tokens: int) -> dict[str, Any]:
        d = _CIorDelta()
        rc = self._lib.m1max_ior_compute_delta(
            ctypes.byref(before), ctypes.byref(after), int(tokens), ctypes.byref(d)
        )
        if rc != 0:
            raise RuntimeError(f"m1max_ior_compute_delta failed with rc={rc}")
        g13_exact = group13_slc_hit_rate_exact(int(d.group13_hits), int(d.group13_misses))
        en = gpu_energy_metrics(max(0, int(d.gpu_energy_nj)), tokens=max(1, int(tokens)), duration_s=d.duration_s)
        return {
            "duration_s": float(d.duration_s),
            "tokens": int(tokens),
            "gfx_fabric_rd_bytes": int(d.gfx_fabric_rd_bytes),
            "gfx_fabric_wr_bytes": int(d.gfx_fabric_wr_bytes),
            "gfx_dcs_rd_bytes": int(d.gfx_dcs_rd_bytes),
            "gfx_dcs_wr_bytes": int(d.gfx_dcs_wr_bytes),
            "ane0_fabric_rd_bytes": int(d.ane0_fabric_rd_bytes),
            "ane0_fabric_wr_bytes": int(d.ane0_fabric_wr_bytes),
            "ane0_dcs_rd_bytes": int(d.ane0_dcs_rd_bytes),
            "ane0_dcs_wr_bytes": int(d.ane0_dcs_wr_bytes),
            "cpu_fabric_rd_bytes": int(d.cpu_fabric_rd_bytes),
            "cpu_fabric_wr_bytes": int(d.cpu_fabric_wr_bytes),
            "cpu_dcs_rd_bytes": int(d.cpu_dcs_rd_bytes),
            "cpu_dcs_wr_bytes": int(d.cpu_dcs_wr_bytes),
            "total_dcs_rd_bytes": int(d.total_dcs_rd_bytes),
            "total_dcs_wr_bytes": int(d.total_dcs_wr_bytes),
            "group11_hits": int(d.group11_hits),
            "group11_misses": int(d.group11_misses),
            "group13_hits": int(d.group13_hits),
            "group13_misses": int(d.group13_misses),
            "group13_slc_hit_rate": _finite_or_none(d.group13_slc_hit_rate),
            "group13_slc_hit_rate_exact": str(g13_exact) if g13_exact is not None else None,
            "gfx_dcs_slc_hit_rate": _finite_or_none(d.gfx_dcs_slc_hit_rate),
            "ane0_dcs_slc_hit_rate": _finite_or_none(d.ane0_dcs_slc_hit_rate),
            "gpu_energy_nj": int(d.gpu_energy_nj),
            "gpu_avg_watts": _finite_or_none(d.gpu_avg_watts),
            "gpu_mj_per_decode": _finite_or_none(d.gpu_mj_per_decode),
            "gpu_tok_per_joule": _finite_or_none(d.gpu_tok_per_joule),
            "gpu_mj_per_decode_exact": en["gpu_mj_per_decode_exact"],
            "gpu_tok_per_joule_exact": en["gpu_tok_per_joule_exact"],
            "gpuph_total_ticks": int(d.gpuph_total_ticks),
            "gpuph_active_ticks": int(d.gpuph_active_ticks),
            "gpuph_p6_ticks": int(d.gpuph_p6_ticks),
            "gpuph_active_duty": _finite_or_none(d.gpuph_active_duty),
            "gpuph_p6_active_fraction": _finite_or_none(d.gpuph_p6_active_fraction),
            "gpuph_weighted_mhz": float(d.gpuph_weighted_mhz),
            "gpuph_p6_locked": bool(d.gpuph_p6_locked),
        }

    def measure(self, tokens: int = 1) -> _MeasureContext:
        """Context manager wrapping a benchmark workload and capturing IOReport deltas."""
        return _MeasureContext(self, tokens=tokens)

    def read_smc_f32(self, key: str) -> tuple[float, int]:
        if len(key) != 4:
            raise ValueError(f"SMC key must be 4 ASCII chars: {key!r}")
        val = ctypes.c_float()
        bits = ctypes.c_uint32()
        rc = self._lib.m1max_smc_read_f32(
            self._ctx, key.encode("ascii"), ctypes.byref(val), ctypes.byref(bits)
        )
        if rc != 0:
            raise RuntimeError(f"m1max_smc_read_f32({key!r}) failed with rc={rc}")
        return (float(val.value), int(bits.value))

    def read_smc_pair_seqlock(
        self, key_a: str = "Tp00", key_b: str = "Tp01", max_retries: int = 8
    ) -> dict[str, Any]:
        if len(key_a) != 4 or len(key_b) != 4:
            raise ValueError("SMC keys must be 4 ASCII chars")
        pair = _CSmcPair()
        rc = self._lib.m1max_smc_read_pair_seqlock(
            self._ctx, key_a.encode("ascii"), key_b.encode("ascii"), int(max_retries), ctypes.byref(pair)
        )
        if rc != 0 or not pair.ok:
            raise RuntimeError(f"m1max_smc_read_pair_seqlock({key_a},{key_b}) failed rc={rc}")
        return {
            "key_a": key_a,
            "key_b": key_b,
            "val_a": float(pair.val_a),
            "val_b": float(pair.val_b),
            "diff_b_minus_a": float(pair.diff_b_minus_a),
            "raw_a_bits": int(pair.raw_a_bits),
            "raw_b_bits": int(pair.raw_b_bits),
            "retries": int(pair.retries),
            "torn_reads": int(pair.torn_reads),
            "ok": bool(pair.ok),
        }

    def read_hid_tdie0(self) -> dict[str, Any]:
        sample = _CHidSample()
        rc = self._lib.m1max_hid_read_tdie0(self._ctx, ctypes.byref(sample))
        if rc != 0 or not sample.ok:
            raise RuntimeError(f"m1max_hid_read_tdie0 failed rc={rc}")
        return {
            "raw_event_val": float(sample.raw_event_val),
            "decoded_val": float(sample.decoded_val),
            "ok": bool(sample.ok),
        }

    def read_hid_power_rail(self, key_or_product: str = "VP0b") -> dict[str, Any]:
        sample = _CHidSample()
        rc = self._lib.m1max_hid_read_power_rail(
            self._ctx, key_or_product.encode("utf-8"), ctypes.byref(sample)
        )
        if rc != 0 or not sample.ok:
            raise RuntimeError(f"m1max_hid_read_power_rail({key_or_product!r}) failed rc={rc}")
        return {
            "rail": key_or_product,
            "raw_event_val": float(sample.raw_event_val),
            "decoded_val": float(sample.decoded_val),
            "was_f32_in_q16": bool(sample.was_f32_in_q16),
            "raw_f32_hex": f"0x{int(sample.raw_f32_bits):08x}",
            "ok": bool(sample.ok),
        }


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="M1 Max unprivileged telemetry CLI")
    p.add_argument("--lib", default=None, help="Path to libm1max_sense.dylib")
    sub = p.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("measure", help="Measure IOReport AMC/GPU-Energy/GPUPH over a window")
    m.add_argument("--duration-ms", type=int, default=250)
    m.add_argument("--tokens", type=int, default=1)

    sq = sub.add_parser("seqlock", help="Read SMC temperature pair with V011b seqlock")
    sq.add_argument("--key-a", default="Tp00")
    sq.add_argument("--key-b", default="Tp01")
    sq.add_argument("--samples", type=int, default=10)

    hd = sub.add_parser("hid", help="Read IOHID PMU tdie0 and decoded 0xff08 power rail")
    hd.add_argument("--rail", default="VP0b")

    sub.add_parser("math-check", help="Run offline pure-math checks (works on Linux)")
    return p


def _run_math_check() -> int:
    checks: list[tuple[str, bool]] = []
    # V018 Group 13 check: naive 50.10% (H=42890000, M=42730000) -> corrected ~0.19%
    corr = group13_slc_hit_rate(42890000, 42730000)
    checks.append(("group13_cold_stream", corr is not None and abs(corr - 0.001868722261153936) < 1e-12))
    checks.append(("group13_zero_guard", group13_slc_hit_rate(0, 0) is None))
    # V001 float32-in-Q16.16 check: VP5b 16162.2266 -> 0x3f223a00 -> 0.633697509765625 V
    val, was_f32, bits = decode_hid_f32_in_q16(16162.2265625)
    checks.append(("hid_f32_decode", was_f32 and bits == 0x3F223A00 and abs(val - 0.633697509765625) < 1e-9))
    val_plain, was_f32_plain, _ = decode_hid_f32_in_q16(3.3052)
    checks.append(("hid_q16_passthrough", (not was_f32_plain) and abs(val_plain - 3.3052) < 1e-9))
    # V011 12-bit SAR /4095 check
    step1 = decode_sar12_q16_step(4095, 1.5)
    checks.append(("sar12_fullscale", abs(step1 - 1.5) < 1e-12))
    # V020 energy check
    em = gpu_energy_metrics(32_000_000_000, tokens=64, duration_s=1.0)
    checks.append(("gpu_energy_math", abs(em["gpu_mj_per_decode"] - 500.0) < 1e-9 and abs(em["gpu_tok_per_joule"] - 2.0) < 1e-9))
    # GPUPH P6 lock check
    p6 = gpuph_p6_summary({"OFF": 100, "P5": 50, "P6": 950})
    checks.append(("gpuph_p6_lock", p6["p6_locked"] is True and p6["p6_active_fraction"] == 0.95))

    failed = [name for name, ok in checks if not ok]
    print(json.dumps({"offline_math_checks": len(checks), "passed": len(checks) - len(failed), "failed": failed}))
    return 0 if not failed else 1


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.cmd == "math-check":
        return _run_math_check()

    with M1MaxSense(lib_path=args.lib) as sense:
        if args.cmd == "measure":
            with sense.measure(tokens=args.tokens) as m:
                time.sleep(max(0.001, args.duration_ms / 1000.0))
            print(json.dumps(m.delta, indent=2))
            return 0
        if args.cmd == "seqlock":
            diffs: list[float] = []
            torn = 0
            last: dict[str, Any] = {}
            for i in range(max(1, args.samples)):
                res = sense.read_smc_pair_seqlock(args.key_a, args.key_b)
                diffs.append(res["diff_b_minus_a"])
                torn += res["torn_reads"]
                last = res
                if i + 1 < args.samples:
                    time.sleep(0.005)
            out = {
                "key_a": args.key_a,
                "key_b": args.key_b,
                "samples": len(diffs),
                "torn_rejected": torn,
                "diff_min": min(diffs),
                "diff_max": max(diffs),
                "spread": max(diffs) - min(diffs),
                "last": last,
            }
            print(json.dumps(out, indent=2))
            return 0
        if args.cmd == "hid":
            td = sense.read_hid_tdie0()
            pr = sense.read_hid_power_rail(args.rail)
            smc_val = None
            if len(args.rail) == 4:
                try:
                    smc_val = sense.read_smc_f32(args.rail)[0]
                except RuntimeError:
                    smc_val = None
            print(json.dumps({"tdie0": td, "power_rail": pr, "smc_f32": smc_val}, indent=2))
            return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
