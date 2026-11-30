"""The trap variant for the benchproof demo: a closed-form "optimization"
that returns instantly - and is off by one. This is the kind of
"optimization" the equivalence gate exists to catch: the fastest
implementation in the world is worthless if the answer is wrong."""


def total(n):
    return n * (n + 1) // 2  # sums 1..n, not 0..n-1: off by exactly n


if __name__ == "__main__":
    print(total(100000))
