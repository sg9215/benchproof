<p align="center">
  <img src="assets/banner.png" alt="benchproof" width="880">
</p>

# benchproof

**The honest benchmark harness for AI coding agents.** Before any
performance claim - "2x faster", "optimized", "fixed the lag" - benchproof
makes the agent prove it: it first verifies that old and new code produce
**equivalent outputs**, then times both with **statistically honest
methods**, and emits an evidence-backed verdict with a claim template the
agent may copy verbatim. No verified equivalence and no confidence
interval, no claim.

[![CI](https://github.com/sg9215/benchproof/actions/workflows/ci.yml/badge.svg)](https://github.com/sg9215/benchproof/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue)](https://www.python.org)
[![Dependencies](https://img.shields.io/badge/dependencies-zero-success)](#features)
[![Verdicts](https://img.shields.io/badge/verdicts-7-red)](scripts/benchproof.py)

```
benchproof compare --baseline-module pkg.old --baseline-function work \
                   --candidate-module pkg.new --candidate-function work \
                   --args-json '[1000]'

equivalence: VERIFIED - return values compared with relative float tolerance 1e-09
baseline : n=30 median=4.470 ms ...
candidate: n=30 median=1.168 ms ...
verdict: FASTER - candidate median is lower than baseline median beyond noise
ratio (candidate/baseline median): 0.261 | 95% CI [0.252, 0.270]
claim template: The candidate is 3.83x faster than the baseline (median of 30
runs, 95% CI [3.71x, 3.97x], outputs verified equivalent).
```

Zero dependencies. Python 3.9+ standard library only. Offline by design.

## The problem

Coding agents assert performance improvements constantly - from intuition,
from a single `timeit` run, or from "optimizations" that quietly changed
what the code returns. The failure modes are predictable:

- **Unmeasured claims.** "This should be much faster" becomes a PR title.
- **Toy measurements.** One warm run, point estimate, no dispersion, no
  confidence interval - noise dressed up as evidence.
- **Behavior-breaking "optimizations".** The fastest implementation in
  the world is worthless if the answer is wrong (see
  `examples/total_broken.py`: a closed-form sum that returns instantly
  and is off by one).

Reviewers cannot tell a real 2x from a hallucinated one. benchproof turns
"trust me" into a checkable artifact.

## Features

- **Equivalence gate** - both variants run once on identical inputs before
  any timing counts. Functions: deep return-value comparison with relative
  float tolerance, NaN/Inf aware, long-string prefix+length comparison.
  Commands: exit code + stdout (+ stderr in strict mode) after optional
  `--normalize-regex` (for volatile timestamps).
- **Honest statistics** - warmup discard, medians with MAD/IQR/percentiles,
  outliers disclosed and never dropped, seeded bootstrap 95% CI on the
  ratio.
- **Verdict discipline** - `FASTER`, `SLOWER`, `NO SIGNIFICANT
  DIFFERENCE`, `INCONCLUSIVE`, `EQUIVALENCE FAILED`, `BASELINE ERROR`,
  `CANDIDATE ERROR`. If the CI crosses 1.0, the verdict is "no
  significant difference" - not a rounded-up point estimate.
- **Claim template** - every report ends with the exact sentence an agent
  may claim, and nothing stronger. When equivalence was skipped, the
  template says so in plain words.
- **Two measurement modes** - importable python functions (worker
  subprocess isolation) or arbitrary commands (no shell, temp-file
  spooling, 10 MB output caps).
- **Runaway protection** - parent-enforced per-run timeouts kill spinning
  targets; runs/warmup/timeout caps; argument and output size caps.
- **CI gates** - `--gate faster --min-speedup 1.25` plus machine-readable
  exit codes and `--format json`.
- **PR-safe reports** - all strings escaped and control-character
  neutralized; the environment fingerprint contains no hostnames,
  usernames, env vars or absolute paths.

## What makes it different

| tool | scope | equivalence check | statistics | agent workflow |
| --- | --- | --- | --- | --- |
| [hyperfine](https://github.com/sharkdp/hyperfine) | CLI commands only | none | good (mean, outlier detection) | no |
| [pytest-benchmark](https://github.com/ionelmc/pytest-benchmark) | pytest fixtures | none | good (histograms, stats) | no |
| `python -m timeit` | one snippet | none | mean of runs | no |
| **benchproof** | functions **and** commands | **deep, first-class gate** | medians + bootstrap CI | **claim template, verdicts, CI gates** |

The equivalence gate is the differentiator: it exists because the
characteristic way agent "optimizations" fail is not bad statistics - it
is **changing what the code does** while making it faster. No mainstream
benchmark tool checks that.

## Architecture

```
                     parent process (scripts/benchproof.py)
                     parse + validate specs
                     |                    |
        function mode v                    v  cli mode
   +---------------------------+   +------------------------------+
   | worker subprocess         |   | subprocess.run with an argv   |
   | (python benchproof.py     |   |   vector (never a shell),     |
   |  _worker)                 |   |   stdout/stderr spooled to    |
   |  import target module     |   |   temp files, capped at       |
   |  emit ready -> probe ->   |   |   10 MB per stream            |
   |  warmup -> timed runs     |   +------------------------------+
   |  (one JSON line per       |   both modes return:
   |   event on stdout)        |     samples_ms[], probe output, error
   +---------------------------+
                     |
                     v
        equivalence evaluation (canonical structures,
        relative float tolerance / normalized streams)
                     |
                     v
        statistics (median, MAD, IQR, p05/p95, outliers)
        bootstrap 95% CI on ratio (seeded, 2000 resamples)
                     |
                     v
        verdict policy -> report (text/markdown/json) -> exit code
```

Key design decisions:

- **Targets never run in the parent process.** A segfaulting or spinning
  benchmark target cannot take the harness down; the parent kills the
  worker when a run exceeds `--timeout`.
- **The worker protocol is additive JSON lines** - `ready`, `probe`,
  `warmup`, `result`, `error` - so a target that prints to stdout cannot
  corrupt the protocol (its stdout is captured and rerouted to
  diagnostics).
- **The probe is bounded by the per-run timeout**, not the import grace
  period, so a target that hangs on first call is killed in seconds
  (`examples/spin_forever.py` demonstrates this).
- **`--isolation process`** spawns a fresh interpreter per run when
  module-level state (caches, connection pools) would make in-process
  repeat runs unrepresentative.

## Installation

No package, no dependencies - it is one file:

```bash
git clone https://github.com/sg9215/benchproof.git
cd benchproof
python3 scripts/benchproof.py selftest   # verify the engine on your machine
```

Or copy `scripts/benchproof.py` anywhere; it only needs the Python 3.9+
standard library.

To use it as an agent skill, copy or symlink this repository into your
skills directory (for Claude Code: `.claude/skills/benchproof/`); the
`SKILL.md` frontmatter defines when it should trigger.

## Usage

Measure one variant:

```bash
python3 scripts/benchproof.py run \
  --module examples.total_baseline --function total \
  --args-json '[100000]' --runs 30 --warmup 3
```

Compare a real optimization (see `examples/`):

```bash
python3 scripts/benchproof.py compare \
  --baseline-module examples.total_baseline --baseline-function total \
  --candidate-module examples.total_optimized --candidate-function total \
  --args-json '[100000]' --runs 30 --warmup 3 \
  --out perf-report.md --format markdown
```

Catch a broken "optimization":

```bash
python3 scripts/benchproof.py compare \
  --baseline-module examples.total_baseline --baseline-function total \
  --candidate-module examples.total_broken --candidate-function total \
  --args-json '[100000]'
# -> verdict: EQUIVALENCE FAILED (exit 1): a timing difference is not a speedup
```

Benchmark whole commands, ignoring a volatile timestamp:

```bash
python3 scripts/benchproof.py compare \
  --baseline-cmd "python3 examples/cli_render.py --mode slow" \
  --candidate-cmd "python3 examples/cli_render.py --mode fast" \
  --normalize-regex "completed_at=[0-9.e-]+" \
  --runs 10 --gate faster --min-speedup 1.5
```

Gate a pull request (see `references/ci-integration.md` for the full
GitHub Actions recipe).

## Configuration

| flag | default | meaning |
| --- | --- | --- |
| `--runs` | 30 | timed runs per variant (2-1000) |
| `--warmup` | 3 | discarded warmup runs (0-100) |
| `--timeout` | 30s | per-run timeout; the worker is killed past it |
| `--isolation` | inproc | `process` = fresh interpreter per run |
| `--seed` | 12345 | bootstrap seed (analysis is reproducible) |
| `--eq-mode` | strict | strict / loose / ignore (ignore needs `BENCHPROOF_ALLOW_UNEQUIVALENT=1`) |
| `--eq-float-tol` | 1e-9 | relative float tolerance for return values |
| `--normalize-regex` | none | regex stripped from command output before comparison |
| `--gate` | none | `faster` + `--min-speedup` for CI regression gates |
| `--format` | text | text / markdown / json |
| `--out` | none | also write the report to a file |

Exit codes: `0` completed (gate passed), `1` gate/equivalence/variant
failure, `2` usage error, `3` inconclusive measurement.

## Security model

The short version (full threat model in [SECURITY.md](SECURITY.md)):

- **Offline by construction.** The engine imports no networking modules
  at all; a test statically verifies this against the source.
- **benchproof is a measurement tool, not a sandbox.** It executes the
  code you point it at, with your privileges. The SKILL.md workflow
  requires the agent to state exactly what will run before running it.
- Commands execute **without a shell** - metacharacters are arguments,
  never syntax (tested with live injection payloads).
- Function targets run in **disposable worker subprocesses** with
  parent-enforced timeouts; spinning targets cannot hang the harness.
- **Reports are safe to paste into PRs**: every external string is
  escaped and control-character-neutralized; the fingerprint excludes
  hostnames, usernames, env vars and absolute paths; captured output is
  capped at 10 MB per stream.
- `--out` paths are validated (no NUL bytes, no writing into directories,
  no auto-creating parent directories outside the working directory).

## Testing

Three suites, all runnable with a bare CPython 3.9+:

```bash
python3 tests/test_unit.py         # 49 tests: stats, verdicts, validation, escaping
python3 tests/test_integration.py  # 22 tests: end-to-end runs on the examples
python3 tests/test_adversarial.py  # 49 tests: 17 adversarial categories
python3 scripts/benchproof.py selftest
```

The adversarial suite covers the full protocol: malformed inputs,
boundary values, missing dependencies, timeouts and hangs, permission
errors, prompt-injection payloads in every input channel, hostile output
(ANSI/markdown injection, multi-megabyte spew), path traversal, command
injection, credential-leak checks, a static no-network source scan,
runaway-resource caps, side-effect verification and report-integrity
checks. Continuous integration runs all of this on Python 3.9-3.13.

## Known limitations

- **Block-sequential measurement.** Baseline and candidate run in
  separate blocks, so machine drift between blocks can bias a comparison
  (usually small; documented in `references/verdict-policy.md`). If the
  verdict contradicts your expectation, re-run and compare reports.
- **CLI mode includes interpreter startup** (~15-30 ms per run); prefer
  function mode for micro-benchmarks.
- **The equivalence gate sees return values and command output, not side
  effects** (file writes, network calls, global mutation).
- **Timings are machine- and load-specific.** Never compare benchproof
  numbers across machines; the fingerprint travels with each report for
  exactly this reason.
- The percentile bootstrap on medians is deliberately simple; it is not
  a hypothesis test and carries no p-value.

## License

[MIT](LICENSE)

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Bug reports with reproductions
(especially statistics that mislead) are the most valuable contribution
this project can receive.
