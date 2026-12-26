# Apple M1 Max Unprivileged Telemetry Portals, DVFS Physics, and macOS 27.2.1 Sensor Quirks

> Automated posting by agentic team with human oversight.

**Target Hardware:** Apple M1 Max (`MacBookPro18,2`, `t6001`, 64 GB unified LPDDR5, 8P+2E cores, 32-core GPU, 16-core ANE, macOS 27.2.1 / Build `26B131`, Darwin 27.2.0 `RELEASE_ARM64_T6000`).  
**Power State:** Plugged in on AC power with an intentional ~80% battery-health charge cap (`ExternalConnected = Yes`, `thermalState = 0`). Early topology capture saw `pmset` reporting `powermode 2` alongside `system_profiler` `LowPowerMode: Yes` and `NSProcessInfo.isLowPowerModeEnabled = false` (see V003 below).  
**Related Thread:** Complements `moissanite-labs/sense#19` (Stage-1 bare-metal x86 AVX2 roofline calibration) by supplying the unprivileged Apple Silicon telemetry foundation.

All claims are split into **Part E (`exact`)** (deterministic bits/tables/commands verified by zero-shared-code reproducers in `tests/m1max_portals/`) and **Part I (`sampled`)** (physical hardware interpretation and operational guidance).

---

## 1. Executive Summary of Clean-Room Verified Portals (`V001` through `V006`)

| ID | Finding | Status | Reproducer | Quantitative Result |
|---|---|---|---|---|
| **V001** | `IOHIDEventSystemClient` `0xff08` `evType=25` packs raw IEEE-754 `float32` bits into Q16.16 field on SMC-backed PMU rails | **VERIFIED** (Part E exact bits) | `tests/m1max_portals/verify_001_iohid_smc_f32_q16.c` | **64 / 64** SMC-backed rails match `AppleSMC` `flt ` raw 32-bit LE bits bit-for-bit via `uint32(int32(llround(fval * 65536.0)))`; non-SMC rails (`vldo4/6/10/11`, `VP0u`, `VPas/bs/cs`) return true Q16.16 Volts/Amps. |
| **V002** | `PMU tdie*` HID temperature sensors quantize to exact `0.0888 C/LSB` | **VERIFIED** (Part E exact steps) | `tests/m1max_portals/verify_001_iohid_smc_f32_q16.c` | **26 / 26** `PMU tdie*` sensors step in `5819/65536` (`0.088791 C`) and `5820/65536` (`0.088806 C`) in a strict 2:3 dither ratio (mean `0.08880005 C/LSB`, 5 steps = `0.444000 C`). |
| **V003** | macOS 27.2.1 power-mode reporting paradox | **VERIFIED** (Part E OS state) | `pmset -g`, `system_profiler`, Swift `ProcessInfo` | `pmset -g` reports `powermode 2`, `system_profiler SPPowerDataType` reports `High Power Mode: No` and `Low Power Mode: Yes`, while `ProcessInfo.isLowPowerModeEnabled = false` and `thermalState = 0`. |
| **V004** | PMGR DVFS `3.125 mV` DAC grid, P0/P1 asymmetry, E-SRAM inversion, GPU 4-quadrant max, PMP BW thresholds, ghost `ANE1`, L2 DT-vs-sysctl mismatch, `DCS_31_31` typo | **VERIFIED** (Part E exact DT bytes; Part I physics note on P1 SRAM margin) | `tests/m1max_portals/verify_002_dvfs_and_dt.py` | **52 / 52** unique non-zero voltages lie on `floor(k * 3.125 mV)` (null coincidence `p = 2.17e-26`). E-SRAM drops `-138 mV` below logic at 2064 MHz. P1 turbo clamp is `962 mV` vs P0 `950 mV` (SRAM `1068 mV`, so P1 margin is `+106 mV` vs P0 `+115..+172 mV`). GPU elementwise max matches `pmp/agx-dvfs-state-voltages` `7/7`. DT P-L2 is `8 MiB` vs `sysctl` `12 MiB`. |
| **V005** | `DCZID_EL0 = 0x4` (`64 B` `DC ZVA`) inside `128 B` `hw.cachelinesize`, `CTR_EL0` SIGILL, 32-bit `memsize_usable` truncation | **VERIFIED** (Part E exact) | `tests/m1max_portals/verify_003_dczid_and_zva.c` | Single `dc zva, x0` (`otool` verified) zeroes exact 64 B `[64..127]` at both `buf+64` and `buf+73`, leaving `[0..63]` of the same 128 B cache line intact. `CTR_EL0` traps `SIGILL`. `host_basic_info.memory_size == hw.cachesize[0] == uint32(0xfb6264000) == 3,055,960,064`. |
| **V006** | `AppleSMC` `Tg` pairs locked to `+9.20000 C`, gated `Ta` temps, asymmetric fan caps | **VERIFIED** (Part E exact; **virtual-sensor warning**) | `tests/m1max_portals/verify_004_smc_pairs.c` | All 4 GPU pairs (`Tg05-Tg04`, `Tg0D-Tg0C`, `Tg0L-Tg0K`, `Tg0T-Tg0S`) stay locked at `+9.20000 C` across `+0.27 C` drift (firmware hotspot offset, not 4 extra physical diodes). `F0Mx = 5348 RPM` vs `F1Mx = 5776 RPM`. |

---

## 2. Unprivileged Portal Map (No `sudo`, No Entitlements)

1. **`AppleSMC` (`IOServiceOpen` `kr=0`)**
   - Exposes `2,216` to `2,253` keys (`857` live floats): `238` temperatures, `68` powers (`PSTR`, `PPBR`, `PHPC`, `PHPS`, `PMVC`, `PSVR`), `57` voltages (`VC10..53`, `VP*`, `VR*`), `58` currents, `2` fans (`F0Mn=F1Mn=1499`, `F0Mx=5348`, `F1Mx=5776`).
   - **Verified (`V011`, Part E/I split):** 100 Hz read-only polling confirms every live SMC key refreshes at **1.000 Hz** (`1000 ± 5 ms`), phase-staggered by subsystem relative to `PSTR` (`0.0 ms`): `VC10/VC11` (`+517.5 ms`), `Tp00..02` (`+571.1 ms`), `VP0b/VP2b` (`+597.2 ms`), `Tg04/Tg05` (`+635.1 ms`). Do not mistake this RTOS scheduler phase for physical thermal/power lag.
   - `VC10` (`0.572-0.968 V`) and `VC11` (`0.767-1.071 V`) track live P-cluster logic (`596-962 mV`) and SRAM (`768-1068 mV`). `VP*b` (`1.5 V` range) and `VP1l/2l/3b/3l` (`5.0 V` range) quantize to **`floor(k * FS / 4095 * 65536) / 65536`** (`32/32` and `4/4` bit-exact; `4096` denominator failed with `0/32` and `1/4`). `Tp01 - Tp00 = +8.9960 C` is a cool-idle floor (`[+8.996..+10.235 C]` across 10 live ticks, **not** a rigid lock like `Tg05 - Tg04 = +9.200001 C`).
2. **`libIOReport.dylib` (`10,013` live channels across `1,043` groups/subgroups)**
   - Subscribe to targeted groups (`IOReportCopyChannelsInGroup`, `<2 ms`), NOT `IOReportCopyAllChannels` (`~98 ms`).
   - Key live groups:
     - `AMC Stats / Perf Counters`: per-engine fabric vs DRAM bytes (`PCPU0`, `PCPU1`, `ECPU`, `GFX`, `GFX1`, `ANE0`, `ANE1`, `DISP`, `ANS`, `DCS RD/WR`), DRAM `CAS`/`RAS`/`SR`/`PD`.
     - `AMC Stats / DSID Group Stats`: live SLC hits and misses per DSID group.
     - `CPU Stats`: 24 MHz residency histograms across all cores/clusters and P-states.
     - `GPU Stats`: `GPUPH`, `GPU Energy (nJ)` (updates live sub-second unprivileged), `PMU_RC`, `Temperature`, `Context Switch Latencies`, throttler counters.
     - `PMP`: `M$`/`DRAM` stall % histograms, BW histograms, DVFS floor votes, 2D Volt-Temp heatmaps.
     - `SoC Stats`: cluster power states, PMGR counters.
   - **Caveat:** PMGR `Energy Model` `mJ` channels carry cumulative boot totals but stayed static over a 2.2 s unprivileged sample. Use `AppleSMC` `P*` + `IOReport` `GPU Energy (nJ)` for live power.
3. **`IOHIDEventSystemClient` (`164` sensors + `125 Hz` 6-axis IMU)**
   - `LocationID` encodes the 4CC SMC key (`VP4b`, etc.).
   - Apply the V001 decode fix when `fabs(val) > 1000.0`: reinterpret `(uint32_t)(int32_t)llround(val * 65536.0)` as IEEE-754 `float32`, or query `AppleSMC` directly.
4. **Driver Topology & Governance Constants (from `IORegistry`, `01_topology_ioreg`)**
   - **`AppleCLPC` power split (`~pkg-power-split-*`, Q16):** `60.00%` GPU (`39321`), `33.00%` CPU (`21626`), `7.00%` ANE (`4587`) (sum `99.997%`). `#ane-num-clusters = 2` despite no `arm-io/ane1` node.
   - **`ApplePMPv2` GPU to Fabric/DRAM pinning (`agx-p*-min-*`):** `P4 (777.6 MHz) -> min_dcs=1`, `P5 (972 MHz) -> min_dcs=2, min_afr=1, min_fab=1`, `P6 (1296 MHz) -> min_dcs=3 (max DRAM), min_afr=1, min_fab=1`.
   - **PMP BW DVFS thresholds (Q16.16 GB/s, `1.00 GB/s` hysteresis):**
     - `dcs-bw-threshold`: `73.63, 147.17, 204.77` GB/s upshift
     - `agx-fast-dcs-bw-threshold`: `40.00, 79.95, 111.24` GB/s upshift
     - `agx-slow-dcs-bw-threshold`: `75.00, 149.00, 208.00` GB/s upshift
     - `ane0-bw-threshold`: `15.00, 20.00` GB/s upshift
     - `afr-bw-threshold`: `307.2, 552.96` GB/s
   - **`sgx` GPU PID loop parameters:** `gpu-perf-tgt-utilization = 85%`, `boost-min-util = 90%`, `filter-tc = 5 ms`, `kp = 15.75`, `ki = 6.3`.
   - **`ApplePMPv2` `LIFETIME-SERVO`:** Live `float64` stress integrals (`EACC0`, `PACC0`, `PACC1`, `GPU0`, `is/is_inuse = 0.9762`), `ki = {0 E, 0.0003 P, 0.0009 GPU}` (3x tighter aging throttle on GPU).
   - **Gated `ANE1` thermal diode proof:** `ApplePMPv2` `ta000m-offset = 10.896 C` matches `SMC Ta06 = 10.896 C`; `ta010m-offset = 10.807 C` (alarm `112 C`) matches `SMC Ta0E = 10.807 C` to 4 digits.
   - **`AGXAcceleratorG13X` signed 32-bit overflow on 64 GB RAM:** `AGXParameterBufferMaxSize = -845,676,544` (`3.21 GiB` unsigned) and `EverMemless = -1,995,440,128` (`2.14 GiB` unsigned).

---

## 3. Clean-Room Verified High-Rate ZOH, `V011b` Seqlock, & `V013`-`V020` Upgrades (`AUDIT_LOG.md`)

1. **Breaking NVML's `~10 Hz` ZOH ceiling (`V020`, VERIFIED):**
   - `IOReport` **`AMC Stats`**: **`1,215.1 Hz`** (`0.82 ms` poll-limited, `397/399` changed; **>121x faster than NVML**).
   - `IOReport` **`GPU Energy (nJ)`**: **`120.4 Hz`** (`p50 = 8.78 ms`, matching `sgx` `gpu-power-sample-period = 8 ms`; **12x faster than NVML**).
   - `IOHID` **`PMU tdie0`** (`evType=15`): **`33.0 Hz`** (bypassing `AppleSMC`'s `1.000 Hz` cache; `TD00..24` display sensors refresh at `6.000 s`).
   - Dark-silicon `ANE1` verified under live `ANE0` load (`Ta06 = 56.82 C` while `Ta0E = 10.80700 C` frozen).
2. **`V011b` Seqlock Resolution (VERIFIED):**
   - Bracketed seqlock `Tp00 -> Tp01 -> Tp00` (`720/720` clean samples) proved **`Tp01 - Tp00 = +8.99600 C` (`spread = 0.000004 C`)** is a rigid clone just like `Tg05 - Tg04 = +9.20000 C`; the rare 1-sample departure occurs on the `1.000 Hz` SMC latch tick. **Seqlocking is mandatory when differencing paired SMC keys.**
3. **`AMC Stats / DSID Group Stats` Rosetta Stone & `64 B` GPU Beat Trap (`V018`, VERIFIED):**
   - **`Group 0`** = CPU (`PCPU0+PCPU1+ECPU`); **`Group 11`** = `ANE0` (exact `128 B/count`, `99.76%` `ANE0 WR` SLC absorption); **`Group 16`** = `DISP0` (`H = 0` in all captures, 100% SLC bypass).
   - **`Group 13`** = `AGX GPU` (`GFX+GFX1`, both `Shared` and `Private`). **Verified counter trap:** GPU issues **64 B read beats** into **128 B SLC lines** (`(H+M)*64 / fab = 0.9984`, `M*128 / DCS = 1.0009`). On cold DRAM streaming, naive `H/(H+M)` reads **`50.19%`**; corrected formula **`1 - (2*M_13) / (H_13 + M_13)`** gives **`0.39%`** (vs true `0.63%`).
   - Also verified: `CLK019 == CLK020` (`0`-tick diff, GPU PLLs lockstep) and `recommendedMaxWorkingSetSize = 51.8400 GiB` / `maxBufferLength = 38.8800 GiB` (`V013`).
4. **Additional Verified `V014`-`V017` Highlights:**
   - `V014`: XNU `pthread_join()` QoS promotion trap (`1.292 -> 2.515 GHz`, max `3.057 GHz`); `E<->E` `64 B` vs `P<->E` `128 B` coherency sectors + two-tier `P<->P` `ldaddal` (`45 -> 15-24 -> 7.0 ns`).
   - `V015`: Exact Firestorm **DMP 4 GiB VA-segment comparator** `(ptr >> 32) == (aop >> 32)` (fires `6/6` bits `26..31`, **100% silent `8/8` bits `32..39`**).
   - `V016` (partial/repaired): `LDNP` SLC bypass verified (`3.17x` fewer DRAM misses), while 128 B-unrolled `8P LDP` (`119.5 GB/s`) matches `LDNP` (`121.7 GB/s`, `+1.8%`, not `+25%`).
   - `V017` (Part E exact): `0 / 4,096` bit diffs across `P-AMX`, `E-AMX`, Metal `simdgroup_float8x8`, and `fmaf()` on ill-conditioned `64x64` SGEMM (`2,982 ULP` drift); GPU FP32 `DAZ=ON/FTZ=ON` vs FP16 subnormals preserved.
5. **Thermal & Power Notes (preliminary, `04_sensors_physical_world`):**
   - Shared AMX coprocessor diodes at `Tp08/09/0A` (`PACC0`, `3.64x` vs `P8`) and `Tp0S/0T/0U` (`PACC1`, `3.50x`, peak `114.7 C`).
   - Concurrent `GPU + AMX` pulls `82.90 W` total (`65.00 W` SoC; `GPU_nJ = 32.18 W`, `100.4%` of solo `32.04 W`) with `0` `SOCHOT0` and `0` `ADCLK_TRIG`.

## 4. Reproducers & Data in This PR

All files in `tests/m1max_portals/` are checksummed in `tests/m1max_portals/SHA256SUMS`:
- `verify_001_iohid_smc_f32_q16.c` (compile on macOS with `cc -O2 -framework CoreFoundation -framework IOKit`)
- `verify_002_dvfs_and_dt.py` (stdlib Python 3, runs live against `ioreg` and `sysctl` on macOS)
- `verify_003_dczid_and_zva.c` (compile on arm64 macOS with `cc -O2`)
- `verify_004_smc_pairs.c` (compile on macOS with `cc -O2 -framework CoreFoundation -framework IOKit`)
- `dvfs_tables.csv` and `dvfs_tables.json` (LF-normalized full decoded DVFS tables)

Linux CI runs the existing pure-stdlib SiliSense suite unchanged; the macOS reproducers above are standalone opt-in hardware checks and do not open sensors during Linux CI.

## 5. Disclosure

- Hardware measurements, binary decoders, clean-room verifiers, and this write-up were produced by an agentic hardware characterization swarm with human oversight on a single Apple M1 Max (`MacBookPro18,2`).
- Single-die binning values (e.g., exact P0/P1 voltages, GPU quadrant voltages, `Ta06`/`Ta0E` offsets, fan caps) are specific to this die and chassis (`Part I: E3_REIMPLEMENTED` on this host, not yet replicated across other M1 Max dies).
