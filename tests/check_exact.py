"""Offline differential verification and real single-edit mutation testing."""

import argparse
from fractions import Fraction
import hashlib
import os
from pathlib import Path
import resource
import shutil
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

ROOT = Path(__file__).resolve().parents[1]
C_FILE = ROOT / "csrc" / "silisense_exact_cert.c"
EVIDENCE = ROOT / "tests" / "certificates.q"
PYTHON = [sys.executable, "-I", "-B"]
BUILDS = {
    "optimized": ["-O3"],
    "sanitized": ["-O1", "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                  "-fno-omit-frame-pointer", "-no-pie"],
}
ENV = dict(os.environ, CUDA_VISIBLE_DEVICES="", OMP_NUM_THREADS="1", WEIGHTS="0",
           ASAN_OPTIONS="detect_leaks=1:halt_on_error=1", UBSAN_OPTIONS="halt_on_error=1")


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def build(source, directory):
    for name, flags in BUILDS.items():
        target = directory / name
        subprocess.run(["gcc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                        *flags, source, "-o", target], check=True, env=ENV)
        yield [target]


def verdicts(command, data):
    result = subprocess.run(command, input=data, capture_output=True, env=ENV, timeout=60)
    lines = result.stdout.splitlines(keepends=True)
    require(not result.stderr and all(x in (b"OK\n", b"REJECT\n") for x in lines),
            f"diagnostics or malformed output from {command}: {result.stderr!r}")
    require(len(lines) == data.count(b"\n") + int(bool(data) and not data.endswith(b"\n")),
            f"missing verdict from {command}")
    rejected = tuple(i for i, x in enumerate(lines) if x == b"REJECT\n")
    require(result.returncode == int(bool(rejected) or not data), f"bad exit from {command}")
    return rejected


# Each tuple changes an independently implemented rule in both languages.
# Recompile both C variants from a fresh single change, with no mutation flags.
EDITS = (
    ("pareto", "row[1] ** k", "row[1] ** (k - 1)", "step < k", "step < k - 1"),
    ("pareto", "a != b and all", "a == b and all", "return strict;", "return !strict;"),
    ("pareto", "min(m) >= 0", "min(m) > 0", "a->tail_margin.n >= 0 && a->thermal_margin.n >= 0",
     "a->tail_margin.n > 0 && a->thermal_margin.n > 0"),
    ("pareto", "cut > lower", "cut < lower", "cmp(bound, lo) > 0", "cmp(bound, lo) < 0"),
    ("pareto", "cut < upper", "cut > upper", "cmp(bound, hi) < 0", "cmp(bound, hi) > 0"),
    ("pareto", "max(self.rate_changes) < 0", "min(self.rate_changes) > 0",
     "changes[i].n < 0", "changes[i].n > 0"),
    ("pareto", "count / (e * t)", "count * e / t", "divq(weighted, e)", "mul(weighted, e)"),
    ("pareto", "self.candidate_harmonic > self.base_harmonic",
     "self.candidate_harmonic < self.base_harmonic",
     "cmp(inverse[1], inverse[0]) < 0", "cmp(inverse[1], inverse[0]) > 0"),
    ("tuner", "max(indices,", "min(indices,", "cmp(speed[i], speed[fastest]) > 0",
     "cmp(speed[i], speed[fastest]) < 0"),
    ("tuner", "Q(3, 20)", "Q(1, 20)", "frac(3, 20)", "frac(1, 20)"),
    ("tuner", "prec / 10", "prec / 5", "divq(prec, q(10))", "divq(prec, q(5))"),
    ("tuner", "a != b and all", "a != b or all", "better && !worse", "better || !worse"),
    ("rails", "m00 * m11 - m01 * m01", "m00 * m11 + m01 * m01",
     "sub(mul(xx, yy), mul(xy, xy))", "add(mul(xx, yy), mul(xy, xy))"),
    ("rails", "keep = 1 - alpha", "keep = alpha", "keep = sub(one, m.alpha)", "keep = m.alpha"),
    ("rails", "peak <= 1 + Q", "peak < 1 + Q", "midpoint)) > 0", "midpoint)) >= 0"),
    ("rails", "step(first, backup, d_hi)", "step(first, request, d_hi)",
     "first, m.backup, second", "first, m.request, second"),
    ("ordinal", "dot = sum(a * b", "dot = sum(a + b", "dot += rank[i] * mapped[i]",
     "dot += rank[i] + mapped[i]"),
    ("ordinal", "at > self._until", "at >= self._until", "cmp(sub(at, start), window) > 0",
     "cmp(sub(at, start), window) >= 0"),
    ("ordinal", "window <= 300", "window < 300", "cmp(duration, q(300)) <= 0",
     "cmp(duration, q(300)) < 0"),
    ("ordinal", "enabled and valid", "(enabled or valid)", "enabled && valid", "(enabled || valid)"),
)


def change(original, old, new):
    require(original.count(old) == 1 and old != new, f"edit must be unique: {old}")
    return original.replace(old, new)


def source_trials(directory, evidence):
    clone = directory / "exact_metrology"
    shutil.copytree(ROOT / "exact_metrology", clone)
    # Include the unchanged reference lens and kernel configuration.
    shutil.copytree(ROOT / "silisense", directory / "silisense")
    code = C_FILE.read_text()
    mutated = directory / "variant.c"
    require(len(set(EDITS)) == len(EDITS), "duplicate edits")
    for i, (module, before, after, c_before, c_after) in enumerate(EDITS, 1):
        path = clone / (module + ".py")
        original = path.read_text()
        path.write_text(change(original, before, after))
        mutated.write_text(change(code, c_before, c_after))
        rejected = verdicts([*PYTHON, clone, "verify"], evidence)
        path.write_text(original)
        require(rejected, f"survived Python mutation {before}")
        for command in build(mutated, directory):
            require(verdicts(command, evidence) == rejected, f"mutation disagreement {c_before}")
        print(f"edit {i:02d} {module} rejected rows {rejected}", flush=True)


def corruptions(evidence):
    """Perturb each claim independently, plus one observation in each proof."""
    for line in evidence.splitlines():
        source, claims = line.split(b" | ")
        fields = claims.split()
        for j, old in enumerate(fields):
            value = Fraction(old.decode("ascii"))
            replacement = 1 - value if value in (0, 1) else value + 1
            bad = fields[:j] + [str(replacement).encode("ascii")] + fields[j+1:]
            yield source + b" | " + b" ".join(bad) + b"\n"
        inputs = source.split()
        # Change a cap, cost, request, order or policy event under stale claims.
        pos = {b"P": 3, b"G": 2, b"T": 4, b"D": -1, b"R": -1, b"M": 2,
               b"A": 3 if inputs[3] == b"0" else 5}[inputs[0]]
        delta = {b"M": 100, b"D": -1}.get(inputs[0], 1)
        inputs[pos] = str(Fraction(inputs[pos].decode("ascii")) + delta).encode()
        yield b" ".join(inputs) + b" | " + claims + b"\n"


def malformed():
    valid = b"A 1 0 0 0 0 0 | 0 1\n"
    for token in (b"+1", b"01", b"-0", b"2/2", b"1/0", b"1/1", b" 1", b"1 ", b"\xff",
                  b"1\x00", b"1.0", b"1e0", b"1" * 65536, b"1\t"):
        yield valid.replace(b"1", token, 1)
    yield b"\n"
    yield valid.replace(b"A", b"Z")
    yield valid.replace(b" | ", b" 0 | ")
    yield valid.replace(b" | ", b" | | ")
    yield valid[:-1] + b" 1\n"
    yield valid[:-1] + b"\r\n"
    # Out-of-range token, cost multiplication and thermal margin subtraction.
    limit = 2**127 - 1
    for e, t, temp in ((limit + 1, 1, 0), (limit, 2, 0), (1, 1, -limit)):
        yield f"P 1 1 2 1 {e} {t} 0 2 {temp} | 1 0 1 0 0 1 1 0 1 -1 -1 0\n".encode()


def extra_cases():
    """Positive controls outside the saved corpus. Include the 32nd mask bit."""
    sys.path.insert(0, str(ROOT))
    from exact_metrology.records import issue
    # Moving a unique maximum farther up preserves all rank claims.
    line, = (row for row in EVIDENCE.read_bytes().splitlines() if row.startswith(b"D "))
    yield line.replace(b" -1/9 |", b" 8/9 |") + b"\n"
    for k in range(1, 9):
        for n in (1, 3, 12, 32):
            points = [(n - i, 1 + (i * k) % 7, Fraction(i % 4, 100), 8 + i % 3, 80)
                      for i in range(n)]
            yield issue("P", (n, k, 10, 80, *(x for p in points for x in p)))
    for n in range(16, 65):
        x = tuple((i * i + n) % 11 for i in range(n))
        yield issue("M", (n, *x, *(Fraction(1, 12 - a) for a in x)))
    for count in range(1, 33):
        yield issue("G", (2, 8, 2, count, 3, 2, 2, 1, 1, 2, 1, 1, 3,
                          1, 1, 4, 4, 2, count, 3, 4, 4, 1))
    for quarter in range(5):
        for eighth in range(9):
            yield issue("R", (Fraction(1, 2), Fraction(1, 4), Fraction(1, 8), Fraction(1, 2),
                              0, 1, 0, 0, Fraction(1, 8), Fraction(1, 8), 1, 1, 1, 2, 1, 1,
                              Fraction(1, 2), 0, Fraction(quarter, 4), Fraction(eighth, 8), 1))
    yield issue("A", (2, 2**127 - 1, 0, 0, 0, 0, 2**127 - 1, 5, 0, 0, 0))
    yield issue("P", (1, 1, 2, 0, 2**127 - 1, 1, 0, 2, 0))


def benchmark(command, evidence):
    # Same records, streaming CLI including parsing, process startup and output.
    count = evidence.count(b"\n") * 200
    payload = evidence * 200
    rates = []
    for _ in range(3):
        start = time.perf_counter()
        require(not verdicts(command, payload), "benchmark rejection")
        rates.append(count / (time.perf_counter() - start))
    return statistics.median(rates)


def run(directory, mutate, bench):
    evidence = EVIDENCE.read_bytes()
    for mode in ([], ["-O"], ["-W", "error"]):
        data = subprocess.check_output([*PYTHON, *mode, ROOT / "exact_metrology", "emit"], env=ENV)
        require(data == evidence, f"replay mismatch {mode}")
    print("three identical replays", hashlib.sha256(evidence).hexdigest())
    trials = list(corruptions(evidence))
    require(len(trials) == len(set(trials)) and len(trials) >= 120, "invalid mutation inventory")
    valid = evidence + b"".join(extra_cases())
    invalid = b"".join(trials) + b"".join(malformed())
    # An invalid record must not desynchronize the next independent proof.
    stream = valid + invalid + evidence
    begin = valid.count(b"\n")
    expected = tuple(range(begin, begin + invalid.count(b"\n")))
    commands = [[*PYTHON, ROOT / "exact_metrology", "verify"], *build(C_FILE, directory)]
    for command in commands:
        actual = verdicts(command, stream)
        require(actual == expected, f"different verdicts at {sorted(set(actual) ^ set(expected))}")
        require(not verdicts(command, b""), "unexpected output on empty stream")
        require(verdicts(command, evidence[:-1]) == (evidence.count(b"\n") - 1,), "truncation")
    print(f"all builds accepted {begin} controls and killed {len(trials)}/{len(trials)} record edits",
          flush=True)
    if bench:
        for command in commands:
            print(Path(command[0]).name, f"{benchmark(command, evidence):.1f} records/s", flush=True)
    if mutate:
        source_trials(directory, evidence)
        print(f"all builds killed {len(EDITS)}/{len(EDITS)} paired source edits")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mutate", action="store_true", help="also rebuild each source mutation")
    parser.add_argument("--bench", action="store_true", help="measure median stream throughput")
    args = parser.parse_args()
    with TemporaryDirectory() as path:
        run(Path(path), args.mutate, args.bench)
    peak = max(resource.getrusage(who).ru_maxrss for who in
               (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN))
    print("peak process RSS (KiB on Linux)", peak)


if __name__ == "__main__":
    main()
