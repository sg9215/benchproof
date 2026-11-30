"""Integration tests for benchproof: real end-to-end invocations of the CLI
on the bundled examples. These do real timing on the local machine, so the
assertions are deliberately robust (orders of magnitude, not percentages).

Run:  python tests/test_integration.py
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE = os.path.join(ROOT, "scripts", "benchproof.py")


def run_engine(args, timeout=180, cwd=ROOT):
    """Run the engine exactly as a user or agent would."""
    return subprocess.run(
        [sys.executable, ENGINE] + args,
        capture_output=True, text=True, timeout=timeout, cwd=cwd)


class TestRunCommand(unittest.TestCase):

    def test_run_function_mode_succeeds(self):
        r = run_engine(["run", "--module", "examples.total_baseline",
                        "--function", "total", "--args-json", "[100000]",
                        "--runs", "5", "--warmup", "1"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("median=", r.stdout)
        self.assertIn("n=5", r.stdout)

    def test_run_reports_target_and_environment(self):
        r = run_engine(["run", "--module", "math", "--function", "hypot",
                        "--args-json", "[3,4]", "--runs", "3", "--warmup", "0"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("math.hypot", r.stdout)
        self.assertIn("python", r.stdout)

    def test_run_json_output_parses(self):
        r = run_engine(["run", "--module", "math", "--function", "hypot",
                        "--args-json", "[3,4]", "--runs", "3", "--warmup", "0",
                        "--format", "json"])
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertEqual(data["mode"], "run")
        self.assertEqual(data["target"]["n"], 3)

    def test_run_writes_report_file(self):
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "report.md")
            r = run_engine(["run", "--module", "math", "--function", "hypot",
                            "--args-json", "[3,4]", "--runs", "3",
                            "--warmup", "0", "--format", "markdown",
                            "--out", out])
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(os.path.isfile(out))
            with open(out, encoding="utf-8") as fh:
                content = fh.read()
            self.assertIn("# benchproof run report", content)


class TestCompareCommand(unittest.TestCase):

    def compare_total(self, candidate, extra=()):
        return run_engine([
            "compare",
            "--baseline-module", "examples.total_baseline",
            "--baseline-function", "total",
            "--candidate-module", candidate,
            "--candidate-function", "total",
            "--args-json", "[100000]",
            "--runs", "10", "--warmup", "1"] + list(extra))

    def test_real_speedup_is_faster(self):
        r = self.compare_total("examples.total_optimized")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("verdict: FASTER", r.stdout)
        self.assertIn("equivalence: VERIFIED", r.stdout)
        self.assertIn("verified equivalent", r.stdout)

    def test_broken_candidate_is_equivalence_failed(self):
        r = self.compare_total("examples.total_broken")
        self.assertEqual(r.returncode, 1)
        self.assertIn("verdict: EQUIVALENCE FAILED", r.stdout)
        self.assertIn("NOT", r.stdout)  # claim template refuses the claim

    def test_identical_variants_are_within_noise(self):
        # Comparing a function against itself: the verdict may legitimately
        # be FASTER / SLOWER / NO SIGNIFICANT DIFFERENCE (block-sequential
        # measurement is exposed to machine drift, as documented in
        # references/verdict-policy.md), but the measured difference must
        # stay small, equivalence must verify, and no error may occur.
        r = self.compare_total("examples.total_baseline")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("equivalence: VERIFIED", r.stdout)
        self.assertIn("verdict:", r.stdout)
        for banned in ("EQUIVALENCE FAILED", "ERROR", "INCONCLUSIVE"):
            self.assertNotIn(banned, r.stdout)
        import re
        m = re.search(r"ratio \(candidate/baseline median\): ([0-9.]+)",
                      r.stdout)
        self.assertIsNotNone(m, r.stdout)
        ratio = float(m.group(1))
        self.assertGreater(ratio, 0.75,
                           "identical code measured 25%+ apart: engine "
                           "artifact or extreme drift")
        self.assertLess(ratio, 1.33,
                        "identical code measured 33%+ apart: engine "
                        "artifact or extreme drift")

    def test_compare_json_has_all_sections(self):
        r = self.compare_total("examples.total_optimized", ["--format", "json"])
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertEqual(data["mode"], "compare")
        for key in ("baseline", "candidate", "equivalence", "verdict",
                    "ratio_ci", "claim_template", "environment"):
            self.assertIn(key, data)
        self.assertEqual(data["verdict"]["verdict"], "FASTER")

    def test_gate_passes_on_real_speedup(self):
        r = self.compare_total("examples.total_optimized",
                               ["--gate", "faster", "--min-speedup", "1.5"])
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_gate_fails_on_identical_variants(self):
        r = self.compare_total("examples.total_baseline",
                               ["--gate", "faster", "--min-speedup", "1.5"])
        self.assertEqual(r.returncode, 1)

    def test_gate_fails_on_insufficient_speedup(self):
        # demand an absurd 100x: the real ~4x must fail the gate honestly
        r = self.compare_total("examples.total_optimized",
                               ["--gate", "faster", "--min-speedup", "100"])
        self.assertEqual(r.returncode, 1)

    def test_process_isolation_mode(self):
        r = self.compare_total("examples.total_optimized",
                               ["--isolation", "process", "--runs", "4",
                                "--warmup", "0"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("verdict: FASTER", r.stdout)

    def test_eq_ignore_requires_optin_env(self):
        r = self.compare_total("examples.total_broken",
                               ["--eq-mode", "ignore"])
        self.assertEqual(r.returncode, 2)  # usage error without env opt-in
        self.assertIn("BENCHPROOF_ALLOW_UNEQUIVALENT", r.stderr)

    def test_mixed_type_args_roundtrip(self):
        r = run_engine(["compare",
                        "--baseline-module", "examples.echo_args",
                        "--baseline-function", "echo",
                        "--candidate-module", "examples.echo_args",
                        "--candidate-function", "echo",
                        "--args-json", '[1, "two", null, [3, {"k": "v"}]]',
                        "--runs", "4", "--warmup", "0"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("equivalence: VERIFIED", r.stdout)


class TestCliMode(unittest.TestCase):

    def test_cli_compare_with_normalization(self):
        r = run_engine(["compare",
                        "--baseline-cmd", sys.executable +
                        " examples/cli_render.py --mode slow",
                        "--candidate-cmd", sys.executable +
                        " examples/cli_render.py --mode fast",
                        "--normalize-regex", "completed_at=[0-9.e-]+",
                        "--runs", "4", "--warmup", "1", "--timeout", "30"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("equivalence: VERIFIED", r.stdout)
        self.assertIn("verdict: FASTER", r.stdout)

    def test_cli_compare_without_normalization_fails_equivalence(self):
        # the volatile timestamp differs -> gate must fail without the regex
        r = run_engine(["compare",
                        "--baseline-cmd", sys.executable +
                        " examples/cli_render.py --mode slow",
                        "--candidate-cmd", sys.executable +
                        " examples/cli_render.py --mode fast",
                        "--runs", "3", "--warmup", "0", "--timeout", "30"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("verdict: EQUIVALENCE FAILED", r.stdout)

    def test_cli_failing_command_is_error(self):
        r = run_engine(["compare",
                        "--baseline-cmd", sys.executable + " -c \"print(1)\"",
                        "--candidate-cmd", sys.executable + " -c \"import sys; sys.exit(3)\"",
                        "--runs", "3", "--warmup", "0", "--timeout", "30"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("CANDIDATE ERROR", r.stdout)


class TestTimeoutEnforcement(unittest.TestCase):

    def test_hanging_function_killed_within_timeout(self):
        import time
        t0 = time.monotonic()
        r = run_engine(["run", "--module", "examples.spin_forever",
                        "--function", "spin", "--runs", "3", "--warmup", "0",
                        "--timeout", "0.5"], timeout=60)
        elapsed = time.monotonic() - t0
        self.assertEqual(r.returncode, 1)
        self.assertIn("timeout", r.stdout.lower())
        self.assertLess(elapsed, 30.0,
                        "parent failed to enforce the per-run timeout")

    def test_slow_sleep_killed_within_timeout(self):
        import time
        t0 = time.monotonic()
        r = run_engine(["run", "--module", "time", "--function", "sleep",
                        "--args-json", "[30]", "--runs", "2", "--warmup", "0",
                        "--timeout", "0.5"], timeout=60)
        elapsed = time.monotonic() - t0
        self.assertEqual(r.returncode, 1)
        self.assertLess(elapsed, 30.0)


class TestSelftest(unittest.TestCase):

    def test_selftest_command_passes(self):
        r = run_engine(["selftest"], timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("selftest passed", r.stdout)


class TestIdempotence(unittest.TestCase):

    def test_input_files_unchanged_by_benchmark(self):
        import hashlib
        target = os.path.join(ROOT, "examples", "total_baseline.py")
        with open(target, "rb") as fh:
            before = hashlib.sha256(fh.read()).hexdigest()
        r = self.r = run_engine(["compare",
                                 "--baseline-module", "examples.total_baseline",
                                 "--baseline-function", "total",
                                 "--candidate-module", "examples.total_optimized",
                                 "--candidate-function", "total",
                                 "--args-json", "[100000]",
                                 "--runs", "4", "--warmup", "0"])
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(target, "rb") as fh:
            after = hashlib.sha256(fh.read()).hexdigest()
        self.assertEqual(before, after)

    def test_bootstrap_seed_reproducibility(self):
        args = ["compare",
                "--baseline-module", "examples.total_baseline",
                "--baseline-function", "total",
                "--candidate-module", "examples.total_optimized",
                "--candidate-function", "total",
                "--args-json", "[100000]",
                "--runs", "6", "--warmup", "0", "--seed", "777",
                "--format", "json"]
        first = json.loads(run_engine(args).stdout)
        # the CI values from identical seed logic are deterministic given
        # the same samples; samples vary, so we check the seed is recorded
        # and the analysis structure is stable across runs
        second = json.loads(run_engine(args).stdout)
        self.assertEqual(first["environment"]["seed"], 777)
        self.assertEqual(second["environment"]["seed"], 777)
        self.assertEqual(first["bootstrap_resamples"],
                         second["bootstrap_resamples"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
