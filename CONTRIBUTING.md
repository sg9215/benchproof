# Contributing

Thanks for considering a contribution. This project's bar is **evidence
over claims** - which applies to the contribution process too.

## Ground rules

- Zero third-party runtime dependencies. Everything must run on a bare
  CPython 3.9+. If you need a library, the answer is no; the standard
  library is the feature.
- No network access, ever. A test statically verifies the absence of
  network imports; CI enforces it.
- Honest reporting is the product. Changes that make reports *look*
  better at the cost of truthfulness (dropping samples, widening
  tolerances silently, rounding verdicts up) will be rejected.
- Tests are not optional. Every behavior change ships with tests; every
  bug fix ships with a regression test that fails before the fix.

## Workflow

1. Fork, then create a branch from `main`.
2. Make the change. Keep the diff focused; one logical change per PR.
3. Run everything locally:

       python3 tests/test_unit.py
       python3 tests/test_integration.py
       python3 tests/test_adversarial.py
       python3 scripts/benchproof.py selftest

4. Update `CHANGELOG.md` under an `Unreleased` heading.
5. Open a pull request describing what changed and **attach a benchproof
   report for any performance-related change to the engine itself** -
   practice what the tool preaches.

## Reporting bugs

The most valuable bug reports for a measurement tool are ones where the
tool *misleads*: a verdict that contradicts the data, statistics that
hide dispersion, escaping that lets target output break the report.
Include the full report (text format) and, if possible, the raw JSON
(`--format json`).

## Reporting security issues

See [SECURITY.md](SECURITY.md) - please use private vulnerability
reporting rather than public issues.
