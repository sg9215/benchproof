"""CLI-mode demo for benchproof: renders a deterministic "report" in two
modes. Both modes print IDENTICAL stdout except for a volatile completed_at
timestamp - pass --normalize-regex 'completed_at=[0-9.e-]+' to compare them
honestly.

Usage:
    python examples/cli_render.py --mode slow
    python examples/cli_render.py --mode fast
"""

import argparse
import time


def busy(duration):
    """Consume wall-clock time without sleeping (a measurable workload)."""
    t0 = time.perf_counter()
    while (time.perf_counter() - t0) < duration:
        pass


def render(mode):
    if mode == "slow":
        # the same rendering work, done the naive way: 8 slow passes
        for _ in range(8):
            busy(0.025)
    else:
        # one efficient pass
        busy(0.010)
    return "rendered 512 objects\nchecksum=97"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("slow", "fast"), default="slow")
    args = ap.parse_args()
    body = render(args.mode)
    print(body)
    print("completed_at=%.6f" % time.time())


if __name__ == "__main__":
    main()
