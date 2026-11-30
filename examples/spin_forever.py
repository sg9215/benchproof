"""Timeout target for the benchproof demo: spins forever. benchproof's
parent process enforces the per-run timeout by killing the worker, so a
runaway target cannot hang the harness. Only ever run this through
benchproof with a small --timeout."""

import time


def spin(seconds=None):
    while True:
        time.perf_counter()
        if seconds is None:
            continue


if __name__ == "__main__":
    spin()
