---
name: benchproof
description: The honest benchmark harness for AI coding agents - before any performance claim ("2x faster", "optimized", "fixed the lag"), run both old and new code through benchproof, which first verifies the variants produce equivalent outputs, then times them with statistically honest methods (warmup discard, medians, MAD, bootstrap confidence interval, outlier disclosure) and emits an evidence-backed verdict - FASTER, SLOWER, NO SIGNIFICANT DIFFERENCE, INCONCLUSIVE or EQUIVALENCE FAILED. Use when the user asks "is this faster", "benchmark it", "how much of a speedup", before writing a performance claim into a commit message, pull request or report, when reviewing someone else's optimization, or to gate performance regressions in CI.
version: 1.0.0
---

# benchproof

**No performance claim without proof: verify outputs, time both variants,
report the honest verdict.**

Agents assert "2x faster" dozens of times a day - from single lucky `timeit`
runs, from intuition, or from "optimizations" that quietly changed what the
code returns. Reviewers cannot tell a real 2x from a hallucinated one.
benchproof closes that gap with a zero-dependency engine:

1. **Equivalence gate.** Both variants run once on identical inputs and their
   outputs are compared first. A refactor that changes results cannot earn
   a speedup verdict - the fastest implementation in the world is worthless
   if the answer is wrong.
2. **Honest timing.** Warmup runs are discarded; every sample is kept and
   disclosed (outliers flagged, never dropped); the comparison uses medians
   with a seeded bootstrap 95% confidence interval, not a point estimate.
3. **Verdict discipline.** If the CI crosses 1.0, the verdict is
   `NO SIGNIFICANT DIFFERENCE`. The report ends with a claim template the
   agent may copy verbatim - and nothing stronger.

## When to trigger

- The user asks whether a change is faster, or by how much.
- You are about to write "faster", "speedup", "optimization" or "improves
  performance" in a commit message, PR description, changelog or report.
- You just refactored something for performance and need evidence.
- You are reviewing someone else's optimization and want to verify it.
- A CI pipeline needs to gate performance regressions (`--gate faster`).

## The rule this skill enforces

> A performance claim is only allowed to paraphrase the benchproof claim
> template. If there is no benchproof report, there is no claim - write
> "unmeasured" instead.

## Workflow

1. **Assemble two variants.** The baseline is the current code (before the
   change, `git stash`, an exported copy, or the old function). The
   candidate is the new code. Both must be importable python functions, or
   runnable commands.
2. **Show the user what will run.** benchproof executes the code you point
   it at with the user's own privileges - it is a measurement tool, not a
   sandbox. State both variant specs before running anything.
3. **Compare.**

       python3 scripts/benchproof.py compare \
         --baseline-module pkg.old --baseline-function work \
         --candidate-module pkg.new --candidate-function work \
         --args-json '[1000]' --runs 30 --warmup 3

   For commands instead of functions:

       python3 scripts/benchproof.py compare \
         --baseline-cmd "python render.py --mode slow" \
         --candidate-cmd "python render.py --mode fast" \
         --normalize-regex "completed_at=[0-9.e-]+" \
         --runs 10

   The `--normalize-regex` strips volatile tokens (timestamps, durations,
   temp paths) from command output before the equivalence comparison -
   never use it to hide a real difference.
4. **Read the verdict and copy the claim template.** If the verdict is
   `EQUIVALENCE FAILED` the candidate changed behavior: fix it or relabel
   the work as a behavior change, not an optimization. If the verdict is
   `INCONCLUSIVE` (exit code 3), increase `--runs`, lengthen the workload,
   or quiet the machine - do not claim anything yet.
5. **Attach the report.** `--out report.md --format markdown` writes the
   evidence file to attach to the PR. `--format json` is for tooling.

## Exit codes

| code | meaning |
| --- | --- |
| 0 | measurement completed (and the CI gate, if any, passed) |
| 1 | gate failed, equivalence failed, or a variant errored |
| 2 | invalid usage (bad module path, malformed JSON, unsafe --out) |
| 3 | inconclusive measurement - no claim permitted |

## Single measurements

`run` measures one variant with the same honesty rules (warmup discard,
full disclosure) but no verdict:

    python3 scripts/benchproof.py run --module examples.total_baseline \
      --function total --args-json '[100000]'

## Equivalence modes

- `--eq-mode strict` (default): exit code + stdout + stderr for commands;
  deep return-value comparison with `--eq-float-tol` for functions.
- `--eq-mode loose`: commands compared on exit code + stdout only.
- `--eq-mode ignore`: skips the gate entirely. Requires setting
  `BENCHPROOF_ALLOW_UNEQUIVALENT=1` so skipping is a deliberate act; the
  report then states in plain words that the timing is NOT evidence of an
  optimization.

## Reference

- Verdict policy and statistics: `references/verdict-policy.md`
- How the equivalence gate works: `references/equivalence.md`
- CI integration recipes: `references/ci-integration.md`
- Worked examples: `examples/` (total_baseline vs total_optimized vs
  total_broken, cli_render, spin_forever, echo_args)

## Safety boundaries

- The engine is offline: no network imports, no telemetry, nothing leaves
  the machine. A test statically verifies the no-network property.
- Targets run in disposable worker subprocesses with parent-enforced
  per-run timeouts; a spinning or crashing target cannot hang the harness.
- Commands execute without a shell (`shlex` + argv), so metacharacters in
  a command string are arguments, never syntax.
- Reports are safe to paste into PRs: all strings are escaped and
  control-character-neutralized; the environment fingerprint contains no
  hostnames, usernames, env vars or absolute paths.
- benchproof is not a sandbox. It measures code the user chose to run;
  never point it at code you would not run directly.
