# Offline rational certificates

Run from the checkout with Python 3.11 or newer. The modules are opt-in and use the standard library. Existing tuning and governor entry points keep their behavior. The independent C11 program needs compiler support for signed 128-bit integers and checked arithmetic builtins. All examples use synthetic inputs.

```sh
export CUDA_VISIBLE_DEVICES="" OMP_NUM_THREADS=1 WEIGHTS=0
python3 -I -B exact_metrology emit | python3 -I -B exact_metrology verify
tmp=$(mktemp -d)
gcc -std=c11 -O3 -Wall -Wextra -Werror csrc/silisense_exact_cert.c -o "$tmp/check"
"$tmp/check" < tests/certificates.q
python3 -I -B -W error tests/check_exact.py --mutate --bench
make test-3mode
sha256sum -c SHA256SUMS
```

The differential check regenerates the saved proofs under three interpreter modes. It checks the same positive controls, field corruptions, malformed records and overflow probes with both C builds and Python. The sanitizer build enables address and undefined behavior checks. With `--mutate` each paired rule change is made on temporary source copies, both C builds are recompiled and the rejected row indices must match exactly. A crash, compiler error, diagnostic or empty rejection set fails the run. The optional speed measurement reports the median of three equal streams including parsing, startup and verdict output. Timings are excluded from the proofs.

## Choosing a kernel

Use integers or `Fraction` throughout. Compare equal amounts of work in consistent units. For the original calibration schema, use `exact_metrology.tuner.ExactKernelAutotuner.select_winners(rows)` with existing configuration objects and exact rates, EDPs, z scores and precursor fractions. Supply unique configuration IDs. Ties retain input order. For hard ceilings use `certify` directly.

```python
from exact_metrology.pareto import certify
from exact_metrology.records import issue, verify

rows = [(1, 5, 0, 5, 80), (3, 4, 0, 5, 80), (5, 1, 0, 5, 80)]
proof = certify(rows, tail_cap=6, thermal_cap=90)
print([i for i, point in enumerate(proof) if point.winner])  # [0, 2]
print(proof[1].support)  # incompatible bounds forced by rows 2 and 0
record = issue("P", (len(rows), 1, 6, 90, *(x for row in rows for x in row)))
print(verify(record))  # True
```

All eligible ties on the four-dimensional frontier at minimum cost are winners. An empty winner set means no eligible row. The `compare` function in the same module examines paired stratum mixes. For rails, call `exact_metrology.rails.certify_rail` with the proposed command, current state and rational model. Its returned `command` is the largest admissible value under the specified barriers. A failed premise raises `ValueError`. No command is sent to hardware.

## Record layout

Each independent ASCII line is `tag inputs | claims` with one space per separator and one final LF. Maximum length including LF is 65,536 bytes. Numeric fields are decimal integers or reduced fractions with positive denominator greater than one. Zero is `0`. Leading plus signs, redundant zeros, trailing fields and alternative encodings fail. Each absolute numerator and denominator is bounded by 2^127 − 1. Python uses arbitrary precision internally. C cancels common factors and rejects on checked intermediate overflow, so large otherwise valid rational proofs can exceed its range.

Both readers emit one `OK` or `REJECT` per record and return failure for empty input or any rejection. They recompute claims for the supplied observations. They cannot authenticate the observations, detect a missing complete record or disprove an equivalent change of scale. Use the manifest for whole-file integrity.

| Tag | Inputs in order | Claims in order |
| --- | --- | --- |
| P | n, k, tail cap, temperature cap, then n rows of energy in J, latency in s, accuracy loss, p99 in s, peak temperature | Per row, cost, two cap margins, full dominator mask, eligible projected dominator mask, frontier and winner bits, lower and upper weights, their binding row indices, signed chord gap |
| G | n, both caps, then n pairs of baseline and candidate rows of count, energy, latency, p99, peak temperature | Both arithmetic rates, both harmonic EDPs, candidate minimum tail and temperature margins, reversal and trap bits, n rate differences |
| T | n, then n rows of effective token count, rate, EDP, z3, z7 and precursor fraction | Rate, EDP and composite winner indices, then n composite scores |
| D | n, then n four-cost rows followed by their n transformed rows | n strict dominator masks |
| R | Row-major A, B, disturbance minima and maxima, box caps, trips, metric diagonal, alpha, backup, state, request | Three symmetric dissipation entries and determinant, global backup lower and upper slack pairs, request upper slack pair, chosen command, chosen lower and upper slack pairs, greedy first and second states, safe first and second states, greedy first and second trip margins, delayed and rounding-hidden trip bits |
| M | n, original observations, transformed observations | Concordant pairs, tied pairs, doubled centered rank dot product, Kendall tau-b, Spearman rho, OP2 curl, visibility edges, cycles, cycles per sample |
| A | n, then n events of time, operation, duration, enabled bit and valid-token-syntax bit | For each event, active-mode bit followed by allow bit |

Indices start at zero. Bit j denotes domination by row j. A binding index of −1 denotes a simplex endpoint. Absent support analysis uses four −1 fields and a zero gap. P and D allow 1–32 rows. T and G allow 2–32, with up to 2^31 − 1 tokens or 1,000,000 samples per stratum and arm. The integer exponent k ranges from 1 to 8. R vectors use thermal rise followed by power. M allows 16–64 nonconstant samples. A allows 1–64 events.

A operations 0 through 7 are telemetry, summary, camera, infrared, raw, unknown, grant and revoke. Only grants have nonzero metadata. The high-level `ordinal.Airlock` computes the public syntax bit from a stripped ASCII token of at least eight characters. Never serialize a token, endpoint path or sensor payload into the symbolic record. See [the analysis](../WHY_ANALYSIS.md) for the exact guarantees and their limits.
