# M1 Max Unprivileged Telemetry Portals (Reproducers & Tables)

Standalone macOS arm64 reproducers for the verified findings documented in
[`../../docs/m1max-telemetry-portals.md`](../../docs/m1max-telemetry-portals.md).
These files are opt-in hardware probes and are not imported by the Linux pure-stdlib CI suite.

Build and run on Apple Silicon macOS (unprivileged, no `sudo`):

```sh
cc -O2 -framework CoreFoundation -framework IOKit verify_001_iohid_smc_f32_q16.c -o verify_001
./verify_001

python3 -I -B verify_002_dvfs_and_dt.py

cc -O2 verify_003_dczid_and_zva.c -o verify_003
./verify_003

cc -O2 -framework CoreFoundation -framework IOKit verify_004_smc_pairs.c -o verify_004
./verify_004
```

Verify checksums with `shasum -a 256 -c SHA256SUMS`.
