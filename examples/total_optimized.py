"""Optimized variant for the benchproof demo: sum 0..n-1 with the C-level
builtin. Returns EXACTLY the same value as total_baseline.total."""


def total(n):
    return sum(range(n))


if __name__ == "__main__":
    print(total(100000))
