# m1max_sense_helper

Reusable unprivileged telemetry helper for Apple Silicon (M1 Max / T6000, macOS).
All measurements stay strictly read-only over internal hardware counters and sensors
(`IOReport`, `AppleSMC`, `IOHID` pages `0xff00` and `0xff08`), with zero microphone,
camera, screen, or user-input capture.

## Implemented Capabilities

1. **High-rate `IOReport` reader (`V020`)**: reads `AMC Stats` physical DRAM (`DCS RD/WR`)
   and fabric bytes across `GFX`, `GFX1`, `ANE0`, `PCPU0`, `PCPU1`, and `ECPU` at
   up to `1,215.1 Hz`, `Energy Model / GPU Energy` (`nJ` at `~120 Hz` / `8 ms`) converted
   to `mJ/decode` and `tok/J`, and `GPU Stats / GPUPH` residency to confirm locked `P6`
   (`1296 MHz`, `>= 85%` duty, `>= 90%` active `P6`).
2. **Direct `IOHID` sensor & `float32`-in-Q16.16 decoder (`V001`, `V020`)**: reads live
   `PMU tdie0` (`~33 Hz`, bypassing the `1.000 Hz` SMC cache) and decodes macOS 27.2.1
   SMC-backed `0xff08` `evType=25` power rails by reinterpreting `round(val * 65536)` as
   IEEE-754 `float32`.
3. **Atomic seqlock `AppleSMC` pair bracketing (`V011b`)**: reads `A1 -> B -> A2` and
   retries whenever `raw_A1 != raw_A2`, rejecting non-atomic read tears across the
   `1.000 Hz` SMC latch tick.
4. **Corrected `Group 13` 64 B GPU beat SLC hit rate (`V018`)**: computes
   `1 - 2 * M_13 / (H_13 + M_13)` with a zero-total guard and exact `Fraction` output.

## Build and Verification

Compiled artifacts default to `../bin/` so the source directory remains free of binaries.

```bash
make all
make test
```

Offline pure-math and hygiene checks (runs on Linux or macOS without native build):

```bash
python3 -I -B m1max_sense.py math-check
python3 -I -B test_m1max_sense.py -v
python3 -I -O -B test_m1max_sense.py -v
python3 -I -B -W error test_m1max_sense.py -v
```

## Usage

### Python Drop-in Context Manager

```python
from m1max_sense import M1MaxSense

with M1MaxSense() as sense:
    with sense.measure(tokens=64) as m:
        run_workload()
    print(m.delta["gfx_dcs_rd_bytes"], m.delta["group13_slc_hit_rate"], m.delta["gpuph_p6_locked"])
    pair = sense.read_smc_pair_seqlock("Tp00", "Tp01")
    tdie = sense.read_hid_tdie0()
```

### C / C++ / ObjC++ Direct Include

Include `m1max_sense.h` and link against `libm1max_sense.dylib` (or compile `m1max_sense.mm`
directly with `-framework Foundation -framework IOKit`).

### Standalone CLI

```bash
../bin/m1max_sense_cli delta --duration-ms 250 --tokens 32
../bin/m1max_sense_cli seqlock --key-a Tp00 --key-b Tp01 --samples 20
../bin/m1max_sense_cli hid VP0b
python3 -I -B m1max_sense.py measure --duration-ms 250 --tokens 32
```
