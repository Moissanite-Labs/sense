"""Run directly with an isolated interpreter or as a module."""

from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from exact_metrology.records import corpus, verify


def main(argv):
    if argv == ["emit"]:
        sys.stdout.buffer.write(corpus())
        return 0
    if argv != ["verify"]:
        raise SystemExit("expected emit or verify")
    stream = sys.stdin.buffer
    seen = failed = False
    while line := stream.readline(65537):
        ok = verify(line)
        while line and not line.endswith(b"\n"):
            line = stream.readline(65537)
        print("OK" if ok else "REJECT")
        seen = True
        failed |= not ok
    return int(not seen or failed)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
