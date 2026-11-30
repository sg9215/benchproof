"""Round-trip target for the benchproof demo: returns its arguments
unchanged. Useful for demonstrating that mixed-type arguments (nested
lists, dicts, unicode, None) survive the worker round-trip and the
canonical comparison."""


def echo(*args, **kwargs):
    return {"args": list(args), "kwargs": kwargs}


if __name__ == "__main__":
    print(echo(1, "two", [3, None], key={"nested": True}))
