"""Baseline variant for the benchproof demo: sum 0..n-1 with a manual
Python loop. Same result as total_optimized.total for every n."""


def total(n):
    t = 0
    for i in range(n):
        t += i
    return t


if __name__ == "__main__":
    print(total(100000))
