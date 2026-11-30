# Verdict policy: how benchproof decides FASTER vs SLOWER vs nothing

This document is the normative specification of the statistics behind every
benchproof verdict. If a report and this document disagree, this document
wins and the report is a bug.

## Why medians and not means

Wall-clock timings have heavy right tails (GC pauses, scheduler noise,
page faults, CPU frequency transitions). A single outlier can move a mean
by more than the effect being measured; a median barely moves. benchproof
therefore compares **medians** and reports means only as context, together
with the standard deviation, the median absolute deviation (MAD), the
interquartile range (IQR) and the 5th/95th percentiles.

## Warmup

The first executions of freshly imported code include interpreter
warm-up, first-touch page faults and lazy initialization. Warmup runs
(default 3, configurable with `--warmup`) are executed and **discarded**
before timing starts. Warmup runs are never reported as samples.

## Outliers are disclosed, never removed

Every timed sample appears in the statistics. Samples beyond the extreme
fence `Q1 - 3*IQR` / `Q3 + 3*IQR` are flagged in the report with their run
number and side, but they stay in the data. Silently deleting samples is
how benchmarks lie; medians make the flags informational rather than
dangerous.

## The comparison statistic

Let `mb` be the median of the baseline samples and `mc` the median of the
candidate samples. The point estimate is the ratio `r = mc / mb`
(candidate over baseline; lower is faster).

Because both medians are themselves noisy estimates, benchproof computes a
**bootstrap 95% confidence interval** for `r`: it resamples both sample
sets with replacement 2000 times (seeded - the same input always yields
the same interval) and takes the 2.5th and 97.5th percentiles of the
resampled ratios.

## The verdict rules

| condition | verdict |
| --- | --- |
| outputs differ (equivalence gate failed) | `EQUIVALENCE FAILED` |
| a variant failed to run / timed out | `BASELINE ERROR` / `CANDIDATE ERROR` |
| fewer than 2 completed runs, non-positive median, or no computable CI | `INCONCLUSIVE` |
| CI upper bound < 1.0 | `FASTER` |
| CI lower bound > 1.0 | `SLOWER` |
| CI contains 1.0 | `NO SIGNIFICANT DIFFERENCE` |

The single most important rule: **if the confidence interval contains 1.0,
the honest verdict is "no significant difference"** - even when the point
estimate looks like a 15% win. Sampling noise is not evidence. Publish the
point estimate as a point estimate, never as a conclusion.

## What INCONCLUSIVE means and how to fix it

`INCONCLUSIVE` (exit code 3) means the measurement could not support any
statement. Common causes and fixes:

- **Too few runs.** Use more `--runs` (30 is the default; 50-100 for noisy
  environments).
- **Workload too short.** If a run is shorter than ~100 microseconds,
  harness overhead and timer granularity dominate. Benchmark a loop over
  the target or a larger input, or use CLI mode on the whole program.
- **Machine too noisy.** Close background work, avoid shared CI runners
  for tight comparisons, or use `--isolation process` if module state
  contaminates in-process repeat runs.

## The gate mode

`--gate faster --min-speedup 1.25` exits 0 only when the verdict is
`FASTER` **and** the point-estimate speedup `1/r` reaches the threshold.
Any other verdict (including `NO SIGNIFICANT DIFFERENCE`) exits 1. Use it
to turn honest measurement into a CI check, not to force a pass.

## Reproducibility

- The bootstrap is seeded (`--seed`, default 12345), so the CI is
  reproducible from the same samples.
- The environment fingerprint (python version, OS family, machine family,
  CPU count, working-directory basename, timestamp) travels with every
  report so a reader knows what machine produced the numbers.
- Wall-clock timings themselves are inherently machine- and load-
  specific: never compare benchproof numbers across machines, and treat
  cross-run drift on the same machine as a signal that the environment,
  not the code, changed.

## Known statistical limitations

- The bootstrap here is a percentile bootstrap on medians of independent
  samples; it is deliberately simple and robust, not a hypothesis test
  with a p-value. Do not read the CI as a frequentist guarantee.
- Paired designs (same machine, alternating runs) can be more powerful for
  tiny effects; benchproof deliberately runs blocks per variant to keep
  the protocol simple and auditable.
- CLI mode measures end-to-end process time, including interpreter
  startup; for sub-100ms commands that overhead can dominate. Prefer
  function mode for micro-benchmarks.
