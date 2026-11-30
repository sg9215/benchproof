# The equivalence gate

The gate answers one question before any timing counts: **do the two
variants actually do the same work?** An "optimization" that changes
outputs is a behavior change wearing a costume.

## Function mode

Each variant is executed once, untimed, with identical arguments. The
worker subprocess serializes the return value into a canonical,
JSON-safe structure:

- `None`, booleans, integers: as-is
- floats: preserved raw so the parent can compare with a tolerance;
  `NaN` and infinities get explicit string markers (NaN equals NaN here)
- strings: verbatim up to 4096 chars, then a prefix plus total length
- lists/tuples: as lists (capped at 4096 elements)
- sets: sorted lists
- dicts: keys stringified, values canonicalized
- bytes: hex of the first 8192 bytes
- anything else: `{"__repr__": "TypeName:repr"}`

The parent compares the two structures recursively. Numbers must agree
within `--eq-float-tol` (default 1e-9) **relative** to the magnitude of
the larger value, so `1000000.0000001` vs `1000000.0000002` passes while
`3.0` vs `3.1` fails. Everything else must match exactly.

### What the gate does NOT check

Side effects. A function that writes a file, mutates a global, sends a
request or prints is only verified through its return value. If the
optimization could plausibly change side effects, say so in the report -
the gate cannot see them.

## CLI mode

Each command runs once, untimed. The comparison covers:

- the exit code, and
- stdout, and (in `--eq-mode strict`, the default) stderr,

after applying `--normalize-regex` (a single regex whose matches are
stripped from both outputs before comparison). Output is spooled to
temporary files and capped at 10 MB per stream; truncation is reported
rather than hidden.

### Normalization discipline

`--normalize-regex` exists for genuinely volatile tokens: wall-clock
timestamps, durations, temp paths, random IDs. It must never be used to
hide a difference the user would care about. If you catch yourself
writing a regex to make a mismatch disappear, the variants are not
equivalent - fix the code or call it a behavior change.

A command that exits non-zero during its probe or any timed run is a
`CANDIDATE ERROR`/`BASELINE ERROR`, not a timing result: benchmarking a
failing command fairly is impossible.

## Deliberate behavior changes

Sometimes the point of a change is different output (a bug fix, a format
change). Then the equivalence gate is knowingly inapplicable:

    BENCHPROOF_ALLOW_UNEQUIVALENT=1 \
    python3 scripts/benchproof.py compare ... --eq-mode ignore

The environment variable makes skipping a deliberate two-step decision,
and the resulting report states in plain words that the timing is NOT
evidence of an optimization. That sentence is non-negotiable: it is what
keeps the ignore hatch honest.

## Why "same length" tricks fail

The classic bad "optimization" returns data with the same shape but
different content (see `examples/total_broken.py`: a closed-form sum that
is off by one). Length checks and smoke glances miss it; a deep
value-by-value comparison does not. That is why the gate compares values,
not shapes.
