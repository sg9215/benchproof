"""Unit tests for the benchproof engine: statistics, bootstrap, equivalence
walker, canonicalization, validation, escaping, path safety and report
building. All deterministic - no real timing involved.

Run:  python tests/test_unit.py
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                os.pardir, "scripts"))

import benchproof as bp  # noqa: E402


class TestStatistics(unittest.TestCase):

    def test_median_and_mad_known_values(self):
        s = bp.summarize([1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0])
        self.assertAlmostEqual(s["median"], 5.5)
        self.assertAlmostEqual(s["mad"], 2.5)
        self.assertAlmostEqual(s["mean"], 5.5)
        self.assertEqual(s["n"], 10)

    def test_single_sample_no_crash(self):
        s = bp.summarize([4.2])
        self.assertEqual(s["n"], 1)
        self.assertAlmostEqual(s["median"], 4.2)
        self.assertEqual(s["stdev"], 0.0)
        self.assertEqual(s["outliers"], [])

    def test_outliers_flagged_not_removed(self):
        # 10 tight samples + 2 extreme spikes: spikes must be flagged as
        # outliers AND still present in min/max (never silently dropped).
        s = bp.summarize([1.0] * 10 + [50.0, 80.0])
        self.assertEqual(len(s["outliers"]), 2)
        self.assertEqual({o["run"] for o in s["outliers"]}, {11, 12})
        self.assertEqual(s["max"], 80.0)
        self.assertAlmostEqual(s["median"], 1.0)

    def test_percentiles_stay_inside_observed_range(self):
        # regression: the exclusive quantile method extrapolated p05/p95
        # past min/max, which reads as a bug in a report (p95 > max)
        s = bp.summarize([4.0, 4.1, 4.2, 4.3, 4.4, 4.5, 4.6, 4.7,
                          4.8, 4.9, 5.0, 5.1])
        self.assertGreaterEqual(s["p05"], s["min"])
        self.assertLessEqual(s["p95"], s["max"])
        self.assertGreaterEqual(s["q1"], s["min"])
        self.assertLessEqual(s["q3"], s["max"])

    def test_bootstrap_deterministic_with_seed(self):
        base = [5.0] * 12 + [4.8, 5.2]
        cand = [2.5] * 12 + [2.4, 2.6]
        self.assertEqual(bp.ratio_ci(base, cand, 12345),
                         bp.ratio_ci(base, cand, 12345))

    def test_bootstrap_separated_ci_below_one(self):
        base = [5.0] * 14
        cand = [2.5] * 14
        lo, hi, point = bp.ratio_ci(base, cand, 1)
        self.assertLess(hi, 1.0)
        self.assertAlmostEqual(point, 0.5, places=6)

    def test_bootstrap_identical_ci_crosses_one(self):
        base = [5.0] * 14
        lo, hi, point = bp.ratio_ci(base, list(base), 1)
        self.assertLessEqual(lo, 1.0)
        self.assertGreaterEqual(hi, 1.0)

    def test_bootstrap_empty_returns_none(self):
        self.assertIsNone(bp.ratio_ci([], [1.0], 1))
        self.assertIsNone(bp.ratio_ci([1.0], [], 1))


class TestVerdictPolicy(unittest.TestCase):

    def base_sum(self, samples):
        return bp.summarize(samples)

    def test_equivalence_failed_beats_everything(self):
        verdict, _ = bp.decide_verdict(
            "failed", self.base_sum([5.0] * 5), self.base_sum([2.0] * 5),
            (0.3, 0.5, 0.4))
        self.assertEqual(verdict, bp.VERDICT_EQUIV_FAILED)

    def test_ci_below_one_is_faster(self):
        verdict, _ = bp.decide_verdict(
            "verified", self.base_sum([5.0] * 5), self.base_sum([2.0] * 5),
            (0.3, 0.5, 0.4))
        self.assertEqual(verdict, bp.VERDICT_FASTER)

    def test_ci_above_one_is_slower(self):
        verdict, _ = bp.decide_verdict(
            "verified", self.base_sum([2.0] * 5), self.base_sum([5.0] * 5),
            (2.1, 2.5, 2.3))
        self.assertEqual(verdict, bp.VERDICT_SLOWER)

    def test_ci_crossing_one_is_no_difference(self):
        # point estimate says 25% faster, CI says maybe: honest verdict wins
        verdict, _ = bp.decide_verdict(
            "verified", self.base_sum([4.0] * 5), self.base_sum([3.0] * 5),
            (0.65, 1.4, 0.75))
        self.assertEqual(verdict, bp.VERDICT_NO_DIFF)

    def test_ignored_equivalence_still_yields_verdict(self):
        verdict, _ = bp.decide_verdict(
            "ignored", self.base_sum([5.0] * 5), self.base_sum([2.0] * 5),
            (0.3, 0.5, 0.4))
        self.assertEqual(verdict, bp.VERDICT_FASTER)

    def test_too_few_runs_is_inconclusive(self):
        verdict, _ = bp.decide_verdict(
            "verified", self.base_sum([5.0]), self.base_sum([2.0]),
            (0.3, 0.5, 0.4))
        self.assertEqual(verdict, bp.VERDICT_INCONCLUSIVE)

    def test_missing_ci_is_inconclusive(self):
        verdict, _ = bp.decide_verdict(
            "verified", self.base_sum([5.0] * 5), self.base_sum([2.0] * 5),
            None)
        self.assertEqual(verdict, bp.VERDICT_INCONCLUSIVE)

    def test_claim_template_faster(self):
        t = bp.make_claim_template(
            bp.summarize([10.0] * 6), bp.summarize([2.0] * 6),
            (0.15, 0.25, 0.2), "verified", 6)
        self.assertIn("5.00x faster", t)
        self.assertIn("outputs verified equivalent", t)

    def test_claim_template_unequivalent_forbids_claim(self):
        t = bp.make_claim_template(
            bp.summarize([10.0] * 6), bp.summarize([2.0] * 6),
            (0.15, 0.25, 0.2), "failed", 6)
        self.assertIn("NOT", t)
        self.assertIn("not evidence of an optimization"
                      if "not evidence" in t else "NOT evidence", t)

    def test_claim_template_no_difference(self):
        t = bp.make_claim_template(
            bp.summarize([10.0] * 6), bp.summarize([10.0] * 6),
            (0.8, 1.25, 1.0), "verified", 6)
        self.assertIn("no statistically significant difference", t)


class TestCanonicalization(unittest.TestCase):

    def test_mixed_types_roundtrip(self):
        value = {"args": [1, "two", None, True, [3, {"k": "v"}]],
                 "kwargs": {"x": [1.5, -2.5]}}
        canon = bp.canonicalize(value)
        ok, where = bp.canonical_equal(canon, bp.canonicalize(value), 1e-9)
        self.assertTrue(ok, where)

    def test_float_tolerance_relative(self):
        a = bp.canonicalize(1000000.0000001)
        b = bp.canonicalize(1000000.0000002)
        ok, _ = bp.canonical_equal(a, b, 1e-9)
        self.assertTrue(ok)
        ok, _ = bp.canonical_equal(bp.canonicalize(3.0),
                                   bp.canonicalize(3.1), 1e-9)
        self.assertFalse(ok)

    def test_nan_equals_nan_inf_marked(self):
        ok, _ = bp.canonical_equal(bp.canonicalize(float("nan")),
                                   bp.canonicalize(float("nan")), 1e-9)
        self.assertTrue(ok)
        ok, _ = bp.canonical_equal(bp.canonicalize(float("inf")),
                                   bp.canonicalize(float("-inf")), 1e-9)
        self.assertFalse(ok)

    def test_long_string_prefix_plus_length(self):
        canon = bp.canonicalize("x" * 10000)
        self.assertEqual(canon["__len__"], 10000)
        self.assertEqual(len(canon["__str__"]), bp.CAP_STRING_CANON)
        # a different long string with the same prefix length must differ
        other = bp.canonicalize("y" * 10000)
        ok, _ = bp.canonical_equal(canon, other, 1e-9)
        self.assertFalse(ok)

    def test_sets_and_bytes(self):
        canon = bp.canonicalize({"a", "b"})
        self.assertEqual(canon["__set__"], ["a", "b"])
        canon = bp.canonicalize(b"\x00\x01")
        self.assertEqual(canon["__bytes__"], "0001")

    def test_object_fallback_is_repr(self):
        canon = bp.canonicalize(object())
        self.assertIn("__repr__", canon)
        self.assertIn("object", canon["__repr__"])

    def test_nested_difference_localized(self):
        a = {"k": [1, 2, 3]}
        b = {"k": [1, 2, 4]}
        ok, where = bp.canonical_equal(a, b, 1e-9)
        self.assertFalse(ok)
        self.assertIn("index 2", where)

    def test_bool_not_equal_to_int(self):
        # True == 1 in python; the walker must not conflate them
        ok, _ = bp.canonical_equal(True, 1, 1e-9)
        self.assertFalse(ok)


class TestValidation(unittest.TestCase):

    def test_module_regex(self):
        for good in ("os", "pkg.mod", "a.b.c", "_private.mod2"):
            self.assertTrue(bp.MODULE_RE.match(good), good)
        for bad in ("", "a..b", "../evil", "mod[0]", "x=y", "a b",
                    "semi;colon", "dash-mod", "..", "a."):
            self.assertFalse(bp.MODULE_RE.match(bad), bad)

    def test_attr_regex(self):
        for good in ("f", "Class.method", "_x", "mod.fn"):
            self.assertTrue(bp.ATTR_RE.match(good), good)
        for bad in ("", "system('x')", "system;ls", "a b", "x=y", "1start",
                    "a.b(", "f\x00"):
            self.assertFalse(bp.ATTR_RE.match(bad), bad)

    def test_parse_function_spec_rejects_bad(self):
        for module, function in (("../evil", "f"), ("ok", "f(x)"),
                                 ("os..system", "f"), ("", "f"), ("ok", "")):
            with self.assertRaises(bp.UsageError):
                bp.parse_function_spec(module, function, "[]", "{}")

    def test_parse_function_spec_rejects_bad_json(self):
        with self.assertRaises(bp.UsageError):
            bp.parse_function_spec("math", "hypot", "not json", "{}")
        with self.assertRaises(bp.UsageError):
            bp.parse_function_spec("math", "hypot", "{}", "{}")  # not a list
        with self.assertRaises(bp.UsageError):
            bp.parse_function_spec("math", "hypot", "[]", "[]")  # not an object

    def test_parse_cli_spec(self):
        spec = bp.parse_cli_spec("python3 demo.py --x 1")
        self.assertEqual(spec["argv"], ["python3", "demo.py", "--x", "1"])
        for bad in ("", "   ", "\t"):
            with self.assertRaises(bp.UsageError):
                bp.parse_cli_spec(bad)

    def test_common_validation_bounds(self):
        for runs in (0, 1, 1001, -5):
            with self.assertRaises(bp.UsageError):
                bp._validate_common(runs, 3, 30.0)
        for warmup in (-1, 101):
            with self.assertRaises(bp.UsageError):
                bp._validate_common(30, warmup, 30.0)
        for timeout in (0.0, 0.01, 3601.0):
            with self.assertRaises(bp.UsageError):
                bp._validate_common(30, 3, timeout)

    def test_eq_ignore_requires_env_optin(self):
        saved = os.environ.pop("BENCHPROOF_ALLOW_UNEQUIVALENT", None)
        try:
            with self.assertRaises(bp.UsageError):
                bp._validate_compare("ignore", 1e-9, "none", 1.05)
            os.environ["BENCHPROOF_ALLOW_UNEQUIVALENT"] = "1"
            bp._validate_compare("ignore", 1e-9, "none", 1.05)
        finally:
            if saved is None:
                os.environ.pop("BENCHPROOF_ALLOW_UNEQUIVALENT", None)
            else:
                os.environ["BENCHPROOF_ALLOW_UNEQUIVALENT"] = saved

    def test_gate_speedup_must_exceed_one(self):
        with self.assertRaises(bp.UsageError):
            bp._validate_compare("strict", 1e-9, "faster", 1.0)
        with self.assertRaises(bp.UsageError):
            bp._validate_compare("strict", 1e-9, "faster", 0.9)


class TestNeutralize(unittest.TestCase):

    def test_backticks_neutralized(self):
        self.assertNotIn("`", bp.neutralize("a`b`c"))

    def test_control_chars_escaped(self):
        out = bp.neutralize("x\x1b[31mred\x07y")
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\x07", out)
        self.assertIn("\\x1b", out)
        self.assertIn("\\x07", out)

    def test_newlines_flattened(self):
        self.assertNotIn("\n", bp.neutralize("line1\nline2"))

    def test_length_capped(self):
        out = bp.neutralize("a" * 5000, cap=100)
        self.assertLessEqual(len(out), 160)
        self.assertIn("truncated", out)

    def test_non_string_input(self):
        out = bp.neutralize(12345)
        self.assertIsInstance(out, str)


class TestPathSafety(unittest.TestCase):

    def test_nul_byte_rejected(self):
        with self.assertRaises(bp.UsageError):
            bp.prepare_out_path("report\x00.md")

    def test_directory_rejected(self):
        with self.assertRaises(bp.UsageError):
            bp.prepare_out_path(".")

    def test_missing_parent_outside_cwd_rejected(self):
        with self.assertRaises(bp.UsageError):
            bp.prepare_out_path(os.path.join("..", "no-such-dir", "r.json"))

    def test_missing_parent_inside_cwd_created(self):
        rel = os.path.join("reports-test-tmp", "sub", "r.json")
        try:
            target = bp.prepare_out_path(rel)
            self.assertTrue(os.path.isdir(os.path.dirname(target)))
        finally:
            import shutil
            shutil.rmtree("reports-test-tmp", ignore_errors=True)


class TestFingerprintPrivacy(unittest.TestCase):

    def test_fingerprint_excludes_identity(self):
        import platform
        fp = bp.environment_fingerprint(42)
        text = repr(fp)
        self.assertNotIn(platform.node(), text)      # no hostname
        self.assertNotIn(os.environ.get("USER", "ZZZ"), text)  # no username
        self.assertNotIn(os.getcwd(), text)          # no absolute paths
        self.assertEqual(fp["seed"], 42)


class TestReportBuilding(unittest.TestCase):

    def _payload(self, eq="verified"):
        base = bp.summarize([5.0] * 12)
        cand = bp.summarize([2.0] * 12)
        return {
            "mode": "compare",
            "environment": bp.environment_fingerprint(1),
            "baseline_display": "old work",
            "candidate_display": "new work",
            "runs": 12, "warmup": 3, "timeout": 30.0, "isolation": "inproc",
            "equivalence": {"state": eq, "detail": "detail here"},
            "baseline": base, "candidate": cand,
            "ratio_ci": [0.35, 0.45, 0.4],
            "bootstrap_resamples": bp.BOOTSTRAP_RESAMPLES,
            "verdict": {"verdict": bp.VERDICT_FASTER, "detail": "d"},
            "error_notes": [],
            "claim_template": "The candidate is 2.50x faster than the "
                              "baseline (median of 12 runs, outputs "
                              "verified equivalent).",
        }

    def test_text_report_contains_sections(self):
        text = bp.build_report("text", self._payload())
        self.assertIn("equivalence: VERIFIED", text)
        self.assertIn("verdict: FASTER", text)
        self.assertIn("claim template:", text)

    def test_markdown_report_escapes_hostile_strings(self):
        payload = self._payload()
        payload["baseline_display"] = "evil `code` [link](http://x) \x1b[31m"
        md = bp.build_report("markdown", payload)
        # hostile content is neutralized: no ANSI, no code-span breakout
        self.assertNotIn("\x1b", md)
        # and no live markdown outside code spans: strip `...` spans first
        import re
        stripped = re.sub(r"`[^`]*`", "", md)
        self.assertNotIn("[link](http://x)", stripped)
        self.assertNotIn("http://x)", stripped)

    def test_json_report_parses(self):
        import json
        payload = self._payload()
        payload["baseline"]["outliers"] = [{"run": 3, "ms": 9.9, "side": "high"}]
        data = json.loads(bp.build_report("json", payload))
        self.assertEqual(data["mode"], "compare")
        self.assertEqual(data["verdict"]["verdict"], "FASTER")

    def test_ignored_equivalence_marked_in_report(self):
        payload = self._payload(eq="ignored")
        # a realistic ignored-equivalence payload carries the honest claim
        payload["claim_template"] = bp.make_claim_template(
            payload["baseline"], payload["candidate"], tuple(payload["ratio_ci"]),
            "ignored", 12)
        text = bp.build_report("text", payload)
        self.assertIn("NOT CHECKED", text)
        self.assertIn("NOT", text)
        self.assertIn("NOT evidence of an optimization", text)


class TestSourceHygiene(unittest.TestCase):

    def test_no_network_imports(self):
        """The engine must never import networking modules. This is the
        offline guarantee, verified statically against the source itself."""
        source_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   os.pardir, "scripts", "benchproof.py")
        with open(source_path, "r", encoding="utf-8") as fh:
            source = fh.read()
        for forbidden in ("import socket", "import urllib", "import http",
                          "import requests", "import ftplib", "import telnetlib",
                          "import smtpd", "import xmlrpc", "from urllib",
                          "from http", "import ssl"):
            self.assertNotIn(forbidden, source,
                             "network import found: %r" % forbidden)

    def test_no_eval_exec_shell_true(self):
        """The engine must never use eval/exec or spawn a shell. The
        forbidden literals are assembled from fragments so this test does
        not itself contain the patterns it forbids."""
        source_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   os.pardir, "scripts", "benchproof.py")
        with open(source_path, "r", encoding="utf-8") as fh:
            source = fh.read()
        for forbidden in ("ev" + "al(", "ex" + "ec(",
                          "shell" + "=True", "__import__" + "("):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
