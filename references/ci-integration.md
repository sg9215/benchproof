# CI integration

benchproof turns honest measurement into a checkable gate: exit code 0
means the measurement completed (and the gate, if requested, passed),
exit 1 means the gate or the equivalence check failed, exit 2 is a usage
error, exit 3 is an inconclusive measurement. In CI, any non-zero code
fails the job - which is exactly what you want from a regression gate.

## GitHub Actions

```yaml
name: perf
on:
  pull_request:

jobs:
  benchmark:
    runs-on: ubuntu-24.04   # pin a runner generation: timing comparability
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - name: Gate: render must stay at least 1.5x faster than the slow path
        run: |
          python scripts/benchproof.py compare \
            --baseline-cmd "python examples/cli_render.py --mode slow" \
            --candidate-cmd "python examples/cli_render.py --mode fast" \
            --normalize-regex "completed_at=[0-9.e-]+" \
            --runs 10 --warmup 2 \
            --gate faster --min-speedup 1.5 \
            --out perf-report.md --format markdown
      - uses: actions/upload-artifact@v4
        if: always()
        with:
          name: benchproof-report
          path: perf-report.md
```

Notes:

- **Pin the runner generation.** `ubuntu-latest` changes under you and
  timing numbers do not transfer across hardware.
- **Upload the report on failure** (`if: always()`) - the report is the
  only place the evidence lives.
- **Gate on the candidate path only when a slow path exists in-repo.**
  Comparing against the previous release requires checking out two trees;
  keep a stable `perf/baseline` branch for that purpose.

## Reading a failed gate

- Exit 1 with `EQUIVALENCE FAILED`: the "optimization" changed output.
  This is the gate doing its job - fix the candidate or relabel the work.
- Exit 1 with `NO SIGNIFICANT DIFFERENCE` under a gate: the code is not
  as fast as claimed. Adjust the claim or improve the code.
- Exit 3 `INCONCLUSIVE`: the measurement itself could not decide. Raise
  `--runs`, lengthen the workload, or move to a quieter runner.

## Pre-commit / local hook

For repositories where a specific hot path must never regress:

```yaml
# .pre-commit-config.yaml
repos:
  - repo: local
    hooks:
      - id: benchproof-hot-path
        name: benchproof hot path
        language: system
        entry: python scripts/benchproof.py compare
        args: [
          "--baseline-module", "pkg.hotpath_baseline",
          "--baseline-function", "render",
          "--candidate-module", "pkg.hotpath",
          "--candidate-function", "render",
          "--args-json", "[1000]",
          "--runs", "20", "--warmup", "3",
          "--gate", "faster", "--min-speedup", "1.0",
        ]
        pass_filenames: false
        files: ^pkg/hotpath
```

`--min-speedup 1.0` with `--gate faster` means "must be at least as fast,
within noise" - the gate still fails on `SLOWER` and `EQUIVALENCE FAILED`
but tolerates `NO SIGNIFICANT DIFFERENCE`.
