"""Repeat a pytest selector under load to measure how often a test flakes.

    python scripts/stress.py --runs 16 --parallel 8 backend/tests/test_local.py::test_x

Each run is its own pytest process (own temp folders). `--parallel` processes run at once, which
loads the machine like a busy suite does. Prints failures per run and a summary; exits 1 if any
run failed. Run it with TEMP and TMP set to the test workspace root and VF_MODEL_CALL_BUDGET=0.
"""
import argparse
import concurrent.futures
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def one(index: int, selectors: list[str], extra: list[str]):
    start = time.monotonic()
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-x", *extra, *selectors],
                          cwd=ROOT, capture_output=True, text=True, errors="replace")
    return index, done.returncode, time.monotonic() - start, done.stdout[-1500:]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--runs", type=int, default=10)
    parser.add_argument("--parallel", type=int, default=4)
    parser.add_argument("--pytest-arg", action="append", default=[], help="extra argument for each pytest run")
    parser.add_argument("selectors", nargs="+")
    args = parser.parse_args()
    if args.parallel > 8:
        parser.error("--parallel above 8 is refused (shared machine)")
    if os.environ.get("VF_MODEL_CALL_BUDGET", "0") != "0":
        parser.error("VF_MODEL_CALL_BUDGET must be 0")
    failed = 0
    started = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(args.parallel) as pool:
        for index, code, seconds, tail in pool.map(lambda i: one(i, args.selectors, args.pytest_arg), range(args.runs)):
            if code:
                failed += 1
                print(f"run {index}: FAILED (exit {code}, {seconds:.0f}s)\n{tail}\n", flush=True)
            else:
                print(f"run {index}: ok ({seconds:.0f}s)", flush=True)
    print(f"{failed} of {args.runs} runs failed at {args.parallel} in parallel, {time.monotonic() - started:.0f}s")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
