# Security Policy

## Reporting a vulnerability

Open a private security advisory on this repository (Security tab ->
Report a vulnerability) or open an issue marked `security` if advisory
access is unavailable. Do not include real credentials, private data or
live exploit payloads against third parties in reports. Expect a response
within a week.

## Threat model

benchproof is a **local measurement tool**. It executes code the operator
chose (a python function to import, or a command to run) and reports
timing statistics. The relevant assets are:

1. the operator's machine and files,
2. the integrity of the measurement (can a benchmark target fake a
   FASTER verdict?),
3. the contents of reports (they get pasted into PRs).

### Trust boundaries

| boundary | trusted side | untrusted side |
| --- | --- | --- |
| operator -> engine | CLI arguments | - |
| engine -> benchmark target | - | the target's code, its return values, its stdout/stderr, its runtime behavior |
| engine -> report reader | report generation | anything the target produced |

The benchmark target is **untrusted**. The operator is trusted but
error-prone (the tool must fail loudly, not silently).

### What is intentionally NOT defended

**benchproof is not a sandbox.** If the operator points it at malicious
code, that code runs with the operator's privileges - exactly as it would
under `python -c "import ..."`. The defense for this is procedural and
stated in SKILL.md: the agent must show the user exactly what will run
before benchmarking. Pointing the tool at untrusted code is out of scope
by design, the same way `python` itself does not promise to run untrusted
scripts safely.

## Security properties (and how each is enforced)

1. **Offline by construction.** The engine imports no networking modules.
   A test (`tests/test_unit.py::TestSourceHygiene` and the adversarial
   Category 14) statically scans the source for network imports and
   fails on any.

2. **No shell execution.** CLI-mode commands are `shlex`-split into argv
   and executed with `shell=False`. Shell metacharacters in a command
   string are arguments, never syntax. Tested with live injection
   payloads (Category 12) asserting no side-effect files are created.

3. **Import/attribute validation.** `--module` must match a dotted python
   identifier pattern; `--function` must match a dotted attribute path.
   Call syntax, operators, traversal segments and whitespace are
   rejected before any import happens (exit 2).

4. **Worker isolation.** Function-mode targets execute in disposable
   subprocesses. A target that segfaults, spins forever or floods stdout
   cannot take the parent down: the parent enforces per-run timeouts by
   killing the worker, and reroutes target stdout (which would otherwise
   corrupt the JSON protocol) to a captured diagnostic buffer.

5. **Report integrity.** Every external string embedded in a report is
   length-capped, control-character-neutralized (ANSI escapes become
   `\x1b`) and backtick-neutralized so it cannot break out of a markdown
   code span. Link/markdown injection is tested (Categories 8 and 17).
   The environment fingerprint deliberately excludes hostnames,
   usernames, environment variables and absolute paths.

6. **Resource caps.** runs <= 1000, warmup <= 100, timeout <= 3600s,
   argument JSON <= 1 MB, captured stdout/stderr <= 10 MB per stream
   (spooled to temp files so huge output cannot exhaust memory first),
   normalization regex <= 10240 chars, canonical structures capped in
   depth and element count.

7. **Path safety.** `--out` rejects NUL bytes, existing directories and
   non-files; missing parent directories are only auto-created inside
   the working directory. Tests cover traversal attempts (Categories 10
   and 11).

8. **No secrets handling.** The engine reads no credentials, sets no
   secrets, and its reports contain nothing from the environment beyond
   python version, OS family, machine family, CPU count and the
   working-directory basename.

9. **Honest failure.** A variant that errors - even after completing
   some timed runs - produces an `ERROR` verdict and exit code 1, never
   a FASTER claim built on partial data. Equivalence failure produces
   exit 1 and a claim template that refuses the claim.

## Measurement integrity

Can a benchmark target *fake* a FASTER verdict? Only by genuinely being
faster while returning equivalent output on the probed input. Attack
surfaces considered:

- **Special-casing the probe input** (detect the benchmark and return
  cached results): possible and out of scope - any benchmark tool that
  calls your code shares this property. Mitigation available to the
  user: `--isolation process` (fresh interpreter per run defeats
  in-memory caches) and varying `--args-json`.
- **Tampering with the harness** (the target imports benchproof and
  rewrites results): the target runs in a separate process and has no
  handle on the parent; it could in principle edit report files on disk
  if it knew the path - but any code with local execution can do that;
  this is the "not a sandbox" boundary again.
- **Timing manipulation** (sleeping in the baseline): the baseline is
  your code; if it lies, the measurement faithfully reports the lie.

## Scope of guarantees

Static source scans prove the absence of network imports, not the
absence of all vulnerabilities. Tests prove the listed behaviors on the
machines that ran them. No claim in this repository constitutes a
security certification.
