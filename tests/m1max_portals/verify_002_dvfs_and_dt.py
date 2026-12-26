#!/usr/bin/env python3
"""
Clean-room independent verification of cartographer's IODeviceTree, DVFS, PMP,
ghost ANE1, cache-size discrepancy, and sysctl/mach truncation claims (V003/V004).
Zero shared code with sibling agents.
"""
import plistlib
import struct
import subprocess
import sys
import ctypes
from collections import defaultdict

def load_ioreg_plist(plane):
    raw = subprocess.check_output(["ioreg", "-p", plane, "-l", "-a"])
    return plistlib.loads(raw)

def walk_tree(node, path="", out=None):
    if out is None:
        out = []
    name = node.get("IORegistryEntryName", "?")
    cur = f"{path}/{name}" if path else name
    out.append((cur, node))
    for ch in node.get("IORegistryEntryChildren", []):
        walk_tree(ch, cur, out)
    return out

def decode_u32_pairs(blob):
    if len(blob) % 8 != 0:
        raise ValueError(f"len={len(blob)}")
    return [struct.unpack_from("<II", blob, i) for i in range(0, len(blob), 8)]

def check_dac_step(v_mv):
    # Check if v_mv == floor(k * 3.125) for some integer k
    # Equivalently, k = ceil(v_mv / 3.125) or floor(v_mv / 3.125)
    # Wait: floor(k * 25 / 8) == v_mv <=> 8*v_mv <= 25*k < 8*(v_mv+1)
    # Check if integer k exists in [ceil(8*v/25), floor((8*(v+1)-1)/25)]
    lo = (8 * v_mv + 24) // 25
    hi = (8 * (v_mv + 1) - 1) // 25
    return (lo <= hi), (lo if lo <= hi else None)

def main():
    dt = load_ioreg_plist("IODeviceTree")
    nodes = walk_tree(dt)
    by_name = defaultdict(list)
    phandles = {}
    for p, n in nodes:
        by_name[n.get("IORegistryEntryName", "")].append((p, n))
        if "AAPL,phandle" in n:
            vph = n["AAPL,phandle"]
            if isinstance(vph, bytes) and len(vph) == 4:
                ph = struct.unpack("<I", vph)[0]
                phandles[ph] = p
            elif isinstance(vph, int):
                phandles[vph] = p

    print("=== 1. PMGR DVFS Voltage-States Raw Binary Audit ===")
    pmgr_nodes = by_name.get("pmgr", [])
    if len(pmgr_nodes) != 1:
        raise ValueError(f"expected 1 pmgr, got {len(pmgr_nodes)}")
    pmgr_path, pmgr = pmgr_nodes[0]
    print(f"pmgr path: {pmgr_path}")

    vs_keys = sorted([k for k in pmgr.keys() if k.startswith("voltage-states")])
    all_voltages = set()
    all_sram_voltages = set()
    tables = {}

    for k in vs_keys:
        blob = pmgr[k]
        if not isinstance(blob, bytes) or len(blob) == 0 or len(blob) % 8 != 0:
            print(f"  {k}: non-pair type={type(blob).__name__} len={len(blob) if isinstance(blob, bytes) else 'N/A'}")
            continue
        pairs = decode_u32_pairs(blob)
        tables[k] = pairs
        for f, v in pairs:
            if v > 0:
                all_voltages.add(v)
        # Also look for matching sram table?
        print(f"  {k:28s}: n={len(pairs):2d} | raw0=({pairs[0][0]}, {pairs[0][1]}mV) .. rawN=({pairs[-1][0]}, {pairs[-1][1]}mV)")

    # Check sram voltage-states keys too
    sram_keys = sorted([k for k in pmgr.keys() if "sram" in k.lower() and "voltage" in k.lower()])
    print("SRAM voltage keys in pmgr:", sram_keys)
    for k in sram_keys:
        blob = pmgr[k]
        if isinstance(blob, bytes) and len(blob) % 8 == 0:
            pairs = decode_u32_pairs(blob)
            tables[k] = pairs
            for f, v in pairs:
                if v > 0:
                    all_sram_voltages.add(v)
            print(f"  {k:28s}: n={len(pairs):2d} | {pairs}")

    # Check voltage-states1 encoding!
    print("\n--- E-cluster voltage-states1 detailed ---")
    for idx, (raw0, v) in enumerate(tables["voltage-states1"]):
        # Test both Hz and Q16-ns period interpretations
        mhz_hz = raw0 / 1e6
        # If raw0 is Q16-ns period: period_ns = raw0 / 65536.0 => freq_MHz = 1000.0 / (raw0 / 65536.0) = 65536000.0 / raw0
        # Wait or if raw0 is Hz directly? Let's print both!
        mhz_q16ns = 65536000.0 / raw0 if raw0 else 0
        print(f"  E[{idx}]: raw0={raw0} (0x{raw0:08x}) | as_MHz={mhz_hz:.3f} | as_Q16ns_MHz={mhz_q16ns:.3f} | V={v} mV")

    # Check E-cluster SRAM key
    for sk in sorted(pmgr.keys()):
        if "states1" in sk or "ecpu" in sk.lower() or "pcpu" in sk.lower():
            val = pmgr[sk]
            if isinstance(val, bytes) and len(val) <= 256:
                print(f"  pmgr[{sk}]: len={len(val)} u32s={struct.unpack('<' + 'I'*(len(val)//4), val) if len(val)%4==0 else val.hex()}")

    print("\n--- P0 (voltage-states5) vs P1 (voltage-states13) ---")
    p0 = tables.get("voltage-states5", [])
    p1 = tables.get("voltage-states13", [])
    p0_sram = tables.get("voltage-states5-sram", [])
    p1_sram = tables.get("voltage-states13-sram", [])
    e_sram = tables.get("voltage-states1-sram", [])
    print(f"  counts: P0={len(p0)}, P1={len(p1)}, P0_sram={len(p0_sram)}, P1_sram={len(p1_sram)}, E_sram={len(e_sram)}")
    for i in range(max(len(p0), len(p1))):
        f0, v0 = p0[i] if i < len(p0) else (0, 0)
        f1, v1 = p1[i] if i < len(p1) else (0, 0)
        s0 = p0_sram[i][1] if i < len(p0_sram) else -1
        s1 = p1_sram[i][1] if i < len(p1_sram) else -1
        m0 = 65536000.0 / f0 if f0 else 0.0
        m1 = 65536000.0 / f1 if f1 else 0.0
        print(f"  P[{i:2d}]: P0={m0:7.2f}MHz {v0:4d}mV (SRAM {s0:4d}mV, d={s0-v0:+4d}) | P1={m1:7.2f}MHz {v1:4d}mV (SRAM {s1:4d}mV, d={s1-v1:+4d}) | P1-P0={v1-v0:+4d}mV")

    if e_sram:
        print("\n--- E-cluster logic vs SRAM ---")
        e0 = tables["voltage-states1"]
        for i in range(len(e0)):
            f, v = e0[i]
            sv = e_sram[i][1] if i < len(e_sram) else -1
            print(f"  E[{i}]: raw={f} ({f/1e6:.2f}MHz or {65536000/f:.2f}MHz) logic={v}mV sram={sv}mV diff={sv-v:+d}mV")

    print("\n--- GPU Quadrants (voltage-states9/14/15/16) vs pmp/agx-dvfs-state-voltages ---")
    gkeys = ["voltage-states9", "voltage-states14", "voltage-states15", "voltage-states16"]
    gtabs = [tables.get(k, []) for k in gkeys]
    n_g = max(len(t) for t in gtabs)
    elem_max = []
    for i in range(n_g):
        freqs = [t[i][0] if i < len(t) else 0 for t in gtabs]
        volts = [t[i][1] if i < len(t) else 0 for t in gtabs]
        mx = max(volts)
        elem_max.append(mx)
        print(f"  G[{i}]: freq={freqs[0]/1e6:7.2f} MHz | Q0..3={volts} mV | max={mx} mV")

    pmp_nodes = by_name.get("pmp", [])
    if pmp_nodes:
        pmp_path, pmp = pmp_nodes[0]
        print(f"pmp path: {pmp_path}")
        for k in ["agx-dvfs-state-voltages", "dcs-bw-threshold", "agx-fast-dcs-bw-threshold", "agx-slow-dcs-bw-threshold", "ane0-bw-threshold"]:
            if k in pmp:
                b = pmp[k]
                u32s = struct.unpack("<" + "I"*(len(b)//4), b) if isinstance(b, bytes) and len(b)%4==0 else b
                if "bw-threshold" in k and isinstance(u32s, tuple):
                    q16 = [round(x / 65536.0, 4) for x in u32s]
                    print(f"  pmp[{k}]: raw={u32s} | Q16={q16}")
                else:
                    print(f"  pmp[{k}]: raw={u32s}")
            else:
                # search child nodes of pmp
                pass
        # Also search all subnodes under pmp for those keys
        pmp_sub = walk_tree(pmp, pmp_path)
        for sp, sn in pmp_sub:
            for k in sn:
                if any(tok in k.lower() for tok in ["agx-dvfs", "bw-threshold", "lts-voltage", "ane1", "dcs-bw"]):
                    b = sn[k]
                    if isinstance(b, bytes) and len(b)%4 == 0 and len(b) <= 128:
                        u32s = struct.unpack("<" + "I"*(len(b)//4), b)
                        q16 = [round(x/65536.0, 4) for x in u32s]
                        print(f"  {sp}[{k}]: u32={u32s} | Q16={q16}")
                    else:
                        print(f"  {sp}[{k}]: {b}")

    print("\n--- 3.125 mV DAC Quantization Check across ALL unique voltages ---")
    # Collect voltages from ALL voltage-states* in pmgr (including sram) AND sgx/pmp if present
    all_v_pmgr = sorted(all_voltages | all_sram_voltages)
    ok_cnt = 0
    bad = []
    for v in all_v_pmgr:
        ok, k = check_dac_step(v)
        if ok:
            ok_cnt += 1
        else:
            bad.append(v)
    print(f"PMGR unique non-zero voltages: total={len(all_v_pmgr)}, match floor(k*3.125mV)={ok_cnt}, mismatches={bad}")
    print(f"Values: {all_v_pmgr}")
    # Null control: what fraction of random integers in [400..1100] match floor(k*3.125)?
    # Density of floor(k*3.125) is 8/25 = 32%!
    import math
    null_hits = sum(1 for v in range(400, 1101) if check_dac_step(v)[0])
    null_p = null_hits / (1101 - 400)
    hyper_p = math.comb(null_hits, ok_cnt) / math.comb(701, ok_cnt) if ok_cnt <= null_hits else 0.0
    print(f"Null control: density of floor(k*3.125) in [400..1100] is {null_hits}/701 = {null_p:.4f}")
    print(f"Chance of {ok_cnt}/{len(all_v_pmgr)} matches: iid={null_p**ok_cnt:.3e}, exact_hypergeometric={hyper_p:.3e}")
    if bad:
        sys.exit(2)

    print("\n=== 2. P-core L2 Cache Size: IODeviceTree vs sysctl ===")
    for p, n in nodes:
        if "l2-cache-size" in n or "l1-dcache-size" in n:
            l2 = struct.unpack("<I", n["l2-cache-size"])[0] if isinstance(n.get("l2-cache-size"), bytes) and len(n["l2-cache-size"])==4 else n.get("l2-cache-size")
            l1d = struct.unpack("<I", n["l1-dcache-size"])[0] if isinstance(n.get("l1-dcache-size"), bytes) and len(n["l1-dcache-size"])==4 else n.get("l1-dcache-size")
            cluster = n.get("cluster-type", b"")
            print(f"  {p}: cluster={cluster} l1d={l1d} l2={l2} ({l2/(1024*1024) if isinstance(l2,int) else l2} MiB)")
    for key in ["hw.perflevel0.l2cachesize", "hw.perflevel1.l2cachesize", "hw.cachelinesize", "hw.memsize", "hw.memsize_usable", "hw.cachesize"]:
        val = subprocess.check_output(["sysctl", "-n", key]).decode().strip()
        print(f"  sysctl {key} = {val}")

    print("\n=== 3. Ghost ANE1 & Phandle 0x14f Check ===")
    ane1_hits = []
    for p, n in nodes:
        if "ane1" in p.lower():
            ane1_hits.append((p, "<node name>"))
        for k, v in n.items():
            if "ane1" in k.lower():
                ane1_hits.append((p, f"prop:{k}"))
            elif isinstance(v, bytes) and b"ANE1" in v:
                ane1_hits.append((p, f"bytes:{k}"))
            elif isinstance(v, str) and "ane1" in v.lower():
                ane1_hits.append((p, f"str:{k}={v}"))
    print(f"Total ANE1 occurrences in IODeviceTree: {len(ane1_hits)}")
    for p, why in ane1_hits[:25]:
        print(f"  {p} -> {why}")
    clpc_nodes = by_name.get("clpc", [])
    for cp, cn in clpc_nodes:
        for k in sorted(cn.keys()):
            if "ane" in k.lower():
                b = cn[k]
                u32s = struct.unpack("<" + "I"*(len(b)//4), b) if isinstance(b, bytes) and len(b)%4==0 else b
                print(f"  {cp}[{k}] = {[hex(x) for x in u32s] if isinstance(u32s, tuple) else u32s}")
    print(f"  Does phandle 0x14f exist in IODeviceTree? {0x14f in phandles} (nearby: {[hex(x) for x in sorted(phandles.keys()) if 0x148 <= x <= 0x155]})")

    print("\n=== 4. SGX / GPU MTR Thermal Sites & Fast-Die Mask ===")
    for p, n in by_name.get("sgx", []):
        for k in sorted(n.keys()):
            if any(t in k.lower() for t in ["mtr", "fast-die", "sochot", "sensor", "temp", "fuse", "quad"]):
                v = n[k]
                if isinstance(v, bytes) and len(v) <= 64:
                    u32s = struct.unpack("<" + "I"*(len(v)//4), v) if len(v)%4==0 else None
                    print(f"  {p}[{k}]: len={len(v)} hex={v.hex()} u32={[hex(x) for x in u32s] if u32s else None}")
                else:
                    print(f"  {p}[{k}]: {v}")

    print("\n=== 5. DCS Typo Check (DCS_31_31 vs DCS_30_31) ===")
    for p, n in nodes:
        for k, v in n.items():
            if isinstance(v, bytes) and b"DCS_31_31" in v:
                idx = v.find(b"DCS_31_31")
                print(f"  Found DCS_31_31 in {p}[{k}]: {v[max(0,idx-24):idx+32]!r}")
            if isinstance(v, bytes) and b"DCS_30_31" in v:
                print(f"  Found DCS_30_31 in {p}[{k}]")

if __name__ == "__main__":
    main()
