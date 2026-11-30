# Changelog

All notable changes to this project are documented in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.0] - 2026-11-30

### Added

- `compare` command: equivalence gate + honest verdict for two variants
  (function mode via worker subprocess, CLI mode without a shell).
- `run` command: single-variant measurement with warmup discard and full
  sample disclosure.
- `selftest` command: engine sanity checks runnable on any machine.
- Equivalence gate with deep canonical comparison, relative float
  tolerance, NaN/Inf handling, long-string prefix+length capping, and
  CLI exit/stdout/stderr comparison with `--normalize-regex`.
- Honest statistics: median, mean, stdev, MAD, IQR, p05/p95, outliers
  flagged (never removed), seeded bootstrap 95% CI on the ratio of
  medians (2000 resamples).
- Verdict policy: FASTER / SLOWER / NO SIGNIFICANT DIFFERENCE /
  INCONCLUSIVE / EQUIVALENCE FAILED / BASELINE ERROR / CANDIDATE ERROR,
  with a copy-verbatim claim template that refuses to claim when
  equivalence was not verified.
- CI gates: `--gate faster --min-speedup N`, exit codes 0/1/2/3, JSON
  output for tooling.
- Worker-subprocess architecture with parent-enforced per-run timeouts,
  `--isolation inproc|process`, additive JSON-line protocol immune to
  target stdout.
- Security hardening: zero network imports (statically tested), no shell
  execution, module/attribute validation, 10 MB output caps with
  temp-file spooling, PR-safe escaping and fingerprints, `--out` path
  validation, runs/warmup/timeout caps.
- Test suites: 49 unit tests, 22 integration tests, 49 adversarial
  tests across 17 categories (120 total).
- Reference documentation: verdict policy, equivalence gate semantics,
  CI integration recipes.
- Examples: honest speedup (`total_baseline` vs `total_optimized`),
  broken "optimization" trap (`total_broken`), CLI demo with volatile
  timestamp normalization (`cli_render`), timeout demo (`spin_forever`),
  argument round-trip demo (`echo_args`).

[1.0.0]: https://github.com/sg9215/benchproof/releases/tag/v1.0.0
