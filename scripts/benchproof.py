#!/usr/bin/env python3
"""benchproof - the honest benchmark harness for AI coding agents.

Before an agent claims "2x faster", benchproof makes it prove the claim:

  1. EQUIVALENCE GATE - baseline and candidate are first executed once each
     on identical inputs and their outputs are compared. A refactor that
     changes results cannot earn a performance verdict.
  2. HONEST TIMING - warmup runs are discarded, every sample is kept and
     disclosed (outliers are flagged, never silently dropped), and the
     comparison uses medians with a bootstrap confidence interval on the
     ratio, not a single lucky run.
  3. VERDICT DISCIPLINE - the tool emits one of: FASTER, SLOWER,
     NO SIGNIFICANT DIFFERENCE, INCONCLUSIVE, EQUIVALENCE FAILED,
     BASELINE ERROR or CANDIDATE ERROR. If the confidence interval crosses
     1.0 the honest verdict is "no significant difference", not a rounding
     of the point estimate.

Security model (see SECURITY.md for the full threat model):

  * Zero network access. This file imports no networking modules at all
    (a test statically verifies this).
  * Function-mode targets run inside a disposable worker subprocess, never
    in this process, so a crashing or spinning target cannot take the
    harness down. Per-run timeouts are enforced by the parent, which kills
    the worker when a run exceeds the deadline.
  * CLI-mode commands are executed without a shell (shlex + exec argv).
    The command runs with the invoking user's privileges - the agent must
    show the command to the user before benchmarking it.
  * All externally supplied strings that appear in reports are escaped and
    control-character-neutralized so target output cannot forge report
    structure or smuggle terminal escape sequences.
  * Reports contain an environment fingerprint (python version, OS family,
    cpu count, working-directory basename) but never hostnames, usernames,
    environment variables or absolute paths.

Python 3.9+ standard library only. No third-party dependencies, ever.
"""

import argparse
import importlib
import io
import json
import math
import os
import platform
import random
import re
import shlex
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from queue import Queue

VERSION = "1.0.0"

# Resource limits (defense against runaway workloads).
CAP_OUTPUT_BYTES = 10 * 1024 * 1024   # max captured stdout/stderr per stream
CAP_TEXT_CHARS = 2000                 # max chars of any string embedded in a report
CAP_STRING_CANON = 4096               # max prefix of a returned string kept for comparison
CAP_ARGSPEC_BYTES = 1024 * 1024       # max size of --args-json / --kwargs-json
MIN_RUNS, MAX_RUNS = 2, 1000
MIN_WARMUP, MAX_WARMUP = 0, 100
MIN_TIMEOUT, MAX_TIMEOUT = 0.05, 3600.0
BOOTSTRAP_RESAMPLES = 2000
DEFAULT_SEED = 12345
IMPORT_DEADLINE_GRACE = 60.0          # seconds for worker start + import + probe
PATTERN_LEN_LIMIT = 10240             # max chars of a --normalize-regex pattern

# Validation patterns: dotted module path and dotted attribute path only.
MODULE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")
ATTR_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")

VERDICT_FASTER = "FASTER"
VERDICT_SLOWER = "SLOWER"
VERDICT_NO_DIFF = "NO SIGNIFICANT DIFFERENCE"
VERDICT_INCONCLUSIVE = "INCONCLUSIVE"
VERDICT_EQUIV_FAILED = "EQUIVALENCE FAILED"
VERDICT_BASELINE_ERROR = "BASELINE ERROR"
VERDICT_CANDIDATE_ERROR = "CANDIDATE ERROR"


class UsageError(Exception):
    """Invalid command line input. Exits with code 2."""


# --------------------------------------------------------------------------
# Safe string handling for reports
# --------------------------------------------------------------------------

def neutralize(text, cap=CAP_TEXT_CHARS):
    """Make an arbitrary string safe to embed in text/markdown reports:
    cap length, strip control characters (including ANSI escapes), and
    neutralize backticks so the string can never break out of a code span."""
    if not isinstance(text, str):
        text = repr(text)
    if len(text) > cap:
        text = text[:cap] + "...[truncated %d chars]" % (len(text) - cap)
    cleaned = []
    for ch in text:
        if ch in ("\n", "\r", "\t"):
            cleaned.append(" ")
        elif ord(ch) < 32 or ord(ch) == 127:
            cleaned.append("\\x%02x" % ord(ch))
        else:
            cleaned.append(ch)
    return "".join(cleaned).replace("`", "'")


def md_span(text, cap=CAP_TEXT_CHARS):
    """Wrap a string in a markdown code span it can never escape."""
    return "`" + neutralize(text, cap) + "`"


# --------------------------------------------------------------------------
# Canonicalization and the equivalence checker
# --------------------------------------------------------------------------

def canonicalize(value, depth=0):
    """Convert an arbitrary Python return value into a JSON-safe structure
    that can be compared across processes. Floats are preserved raw so the
    parent can compare them with a tolerance; NaN/Inf get string markers;
    long strings keep a 4096-char prefix plus their length."""
    if depth > 24:
        return {"__repr__": neutralize(repr(value), 200)}
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, float):
        if math.isnan(value):
            return {"__float__": "nan"}
        if math.isinf(value):
            return {"__float__": "inf" if value > 0 else "-inf"}
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        if len(value) > CAP_STRING_CANON:
            return {"__str__": value[:CAP_STRING_CANON], "__len__": len(value)}
        return value
    if isinstance(value, (list, tuple)):
        return [canonicalize(v, depth + 1) for v in value[:4096]]
    if isinstance(value, (set, frozenset)):
        try:
            items = sorted(value)
        except TypeError:
            items = list(value)
        return {"__set__": [canonicalize(v, depth + 1) for v in items[:4096]]}
    if isinstance(value, dict):
        out = {}
        for k, v in list(value.items())[:4096]:
            out[str(k) if not isinstance(k, str) else k] = canonicalize(v, depth + 1)
        return out
    if isinstance(value, (bytes, bytearray)):
        return {"__bytes__": bytes(value[:8192]).hex()}
    # Last resort: type name + repr, capped and neutralized.
    return {"__repr__": "%s:%s" % (type(value).__name__,
                                   neutralize(repr(value), 300))}


def canonical_equal(a, b, float_tol, depth=0):
    """Recursive comparison of two canonical structures with a float
    tolerance. Returns (equal: bool, where: str)."""
    if depth > 24:
        return True, ""
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b, ""
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        a, b = float(a), float(b)
        if math.isnan(a) or math.isnan(b):
            return (math.isnan(a) and math.isnan(b)), ""
        tol = float_tol * max(1.0, abs(a), abs(b))
        return abs(a - b) <= tol, ""
    if isinstance(a, dict) and isinstance(b, dict):
        if set(a.keys()) != set(b.keys()):
            missing = sorted(set(a.keys()) ^ set(b.keys()))[:8]
            return False, "keys differ: %s" % neutralize(str(missing))
        for k in a:
            ok, where = canonical_equal(a[k], b[k], float_tol, depth + 1)
            if not ok:
                return False, "at key %r: %s" % (k, where)
        return True, ""
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return False, "length %d vs %d" % (len(a), len(b))
        for i, (x, y) in enumerate(zip(a, b)):
            ok, where = canonical_equal(x, y, float_tol, depth + 1)
            if not ok:
                return False, "at index %d: %s" % (i, where)
        return True, ""
    return a == b, ""


# --------------------------------------------------------------------------
# Statistics
# --------------------------------------------------------------------------

def summarize(samples_ms):
    """Honest summary of timing samples (milliseconds). Every sample is
    kept; extreme outliers are flagged, never removed."""
    n = len(samples_ms)
    s = {
        "n": n,
        "median": statistics.median(samples_ms),
        "mean": statistics.fmean(samples_ms),
        "min": min(samples_ms),
        "max": max(samples_ms),
        "stdev": statistics.stdev(samples_ms) if n >= 2 else 0.0,
    }
    med = s["median"]
    s["mad"] = statistics.median([abs(x - med) for x in samples_ms])
    if n >= 4:
        # method="inclusive" (Type 7, the numpy/Excel convention): quantiles
        # interpolate within the observed range, so p05/p95 can never fall
        # outside [min, max] - the "exclusive" method extrapolates past the
        # extremes, which reads as a bug in a report.
        q = statistics.quantiles(samples_ms, n=4, method="inclusive")
        twentieths = statistics.quantiles(samples_ms, n=20, method="inclusive")
        s["q1"], s["q3"] = q[0], q[2]
        s["iqr"] = q[2] - q[0]
        s["p05"], s["p95"] = twentieths[0], twentieths[18]
        fence_lo = q[0] - 3.0 * s["iqr"]
        fence_hi = q[2] + 3.0 * s["iqr"]
        s["outliers"] = [
            {"run": i + 1, "ms": x, "side": "high" if x > fence_hi else "low"}
            for i, x in enumerate(samples_ms)
            if x > fence_hi or x < fence_lo
        ]
    else:
        s["q1"] = s["q3"] = s["iqr"] = s["p05"] = s["p95"] = None
        s["outliers"] = []
    s["rel_mad"] = (s["mad"] / med) if med and med > 0 else None
    return s


def ratio_ci(baseline_ms, candidate_ms, seed, resamples=BOOTSTRAP_RESAMPLES):
    """Bootstrap 95% CI of median(candidate) / median(baseline).
    Seeded, therefore reproducible. Returns (lo, hi, point) or None."""
    if not baseline_ms or not candidate_ms:
        return None
    rng = random.Random(seed)
    nb, nc = len(baseline_ms), len(candidate_ms)
    ratios = []
    for _ in range(resamples):
        b = [baseline_ms[rng.randrange(nb)] for _ in range(nb)]
        c = [candidate_ms[rng.randrange(nc)] for _ in range(nc)]
        mb, mc = statistics.median(b), statistics.median(c)
        if mb > 0 and mc >= 0:
            ratios.append(mc / mb)
    if len(ratios) < max(100, resamples // 10):
        return None
    ratios.sort()
    lo = ratios[int(0.025 * len(ratios))]
    hi = ratios[int(math.ceil(0.975 * len(ratios))) - 1]
    mb = statistics.median(baseline_ms)
    mc = statistics.median(candidate_ms)
    point = (mc / mb) if mb > 0 else None
    return (lo, hi, point)


def decide_verdict(eq_state, base_sum, cand_sum, ci):
    """Apply the verdict policy. eq_state is 'verified', 'failed' or
    'ignored'. Returns (verdict, detail)."""
    if eq_state == "failed":
        return VERDICT_EQUIV_FAILED, \
            "variants produce different outputs; a timing difference is not a speedup"
    if base_sum["n"] < 2 or cand_sum["n"] < 2:
        return VERDICT_INCONCLUSIVE, "not enough completed runs for a comparison"
    if base_sum["median"] <= 0 or cand_sum["median"] < 0:
        return VERDICT_INCONCLUSIVE, "non-positive median duration; measurement is not meaningful"
    if ci is None:
        return VERDICT_INCONCLUSIVE, "bootstrap could not produce a confidence interval"
    lo, hi, _point = ci
    if hi < 1.0:
        return VERDICT_FASTER, "candidate median is lower than baseline median beyond noise"
    if lo > 1.0:
        return VERDICT_SLOWER, "candidate median is higher than baseline median beyond noise"
    return VERDICT_NO_DIFF, "95% CI of the ratio crosses 1.0"


def speedup_phrase(base_sum, cand_sum):
    """Human phrase for the median point estimate."""
    mb, mc = base_sum["median"], cand_sum["median"]
    if mb <= 0 or mc < 0:
        return "not computable"
    if mc < mb:
        return "%.2fx faster" % (mb / mc)
    if mc > mb:
        return "%.2fx slower" % (mc / mb)
    return "identical medians"


# --------------------------------------------------------------------------
# Variant specs
# --------------------------------------------------------------------------

def parse_function_spec(module, function, args_json, kwargs_json):
    if not module or not MODULE_RE.match(module):
        raise UsageError("invalid --module %r: must be a dotted python module path"
                         % neutralize(module, 100))
    if not function or not ATTR_RE.match(function):
        raise UsageError("invalid --function %r: must be a dotted attribute path"
                         % neutralize(function, 100))
    args = _parse_json_arg(args_json or "[]", "args")
    kwargs = _parse_json_arg(kwargs_json or "{}", "kwargs")
    if not isinstance(args, list):
        raise UsageError("--args-json must be a JSON array of positional arguments")
    if not isinstance(kwargs, dict):
        raise UsageError("--kwargs-json must be a JSON object")
    return {"kind": "function", "module": module, "function": function,
            "args": args, "kwargs": kwargs}


def parse_cli_spec(cmd):
    if not cmd or not cmd.strip():
        raise UsageError("empty --cmd")
    argv = shlex.split(cmd)
    if not argv:
        raise UsageError("could not parse command")
    return {"kind": "cli", "argv": argv, "display": " ".join(argv)}


def _parse_json_arg(text, label):
    if len(text.encode("utf-8", "replace")) > CAP_ARGSPEC_BYTES:
        raise UsageError("--%s-json exceeds %d bytes" % (label, CAP_ARGSPEC_BYTES))
    try:
        return json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise UsageError("--%s-json is not valid JSON: %s" % (label, neutralize(str(exc), 200)))


def spec_display(spec):
    if spec["kind"] == "function":
        payload = list(spec["args"])
        if spec["kwargs"]:
            payload.append(spec["kwargs"])
        call = "%s.%s(%s)" % (spec["module"], spec["function"],
                              json.dumps(payload)[:400])
        return neutralize(call, 500)
    return neutralize(spec["display"], 500)


# --------------------------------------------------------------------------
# Function-mode worker (runs in a disposable subprocess)
# --------------------------------------------------------------------------

def _worker_emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def _worker_main():
    """Internal: read a JSON spec from stdin, run the benchmark target,
    emit JSON events (one per line) on stdout. Never call directly."""
    try:
        raw = sys.stdin.buffer.read(CAP_ARGSPEC_BYTES + 65536)
        spec = json.loads(raw.decode("utf-8", "replace"))
        runs = int(spec["runs"])
        warmup = int(spec["warmup"])
        probe = bool(spec.get("probe", False))
        argv_mode = spec["kind"] == "cli"
        if argv_mode or runs < 0 or warmup < 0:
            raise ValueError("bad spec")
    except Exception as exc:  # noqa: BLE001 - worker must never crash silently
        _worker_emit({"type": "error", "stage": "setup",
                      "message": neutralize(repr(exc), 400)})
        return 1

    # The target module may live in the caller's cwd or next to this script.
    for path in (os.getcwd(), os.path.dirname(os.path.abspath(__file__))):
        if path not in sys.path:
            sys.path.insert(0, path)

    captured = io.StringIO()

    def call_target(target, args, kwargs):
        """Run the target with its stdout captured so user-module prints
        cannot corrupt the JSON protocol on our stdout."""
        old = sys.stdout
        sys.stdout = captured
        try:
            return target(*args, **kwargs)
        finally:
            sys.stdout = old

    try:
        module = call_target(importlib.import_module, [spec["module"]], {})
        target = module
        for attr in spec["function"].split("."):
            target = getattr(target, attr)
    except Exception as exc:  # noqa: BLE001
        _worker_emit({"type": "error", "stage": "import",
                      "message": neutralize(repr(exc), 400)})
        return 1

    # Signal that import finished so the parent can tighten its deadline:
    # everything after this point (probe, warmup, runs) must respect the
    # per-run timeout, not the import grace period.
    _worker_emit({"type": "ready"})

    if probe:
        try:
            value = call_target(target, spec["args"], spec["kwargs"])
            _worker_emit({"type": "probe", "value": canonicalize(value)})
        except Exception as exc:  # noqa: BLE001
            _worker_emit({"type": "error", "stage": "probe",
                          "message": neutralize(repr(exc), 400)})
            return 1

    for i in range(warmup):
        try:
            call_target(target, spec["args"], spec["kwargs"])
        except Exception as exc:  # noqa: BLE001
            _worker_emit({"type": "error", "stage": "warmup",
                          "message": neutralize(repr(exc), 400)})
            return 1
        _worker_emit({"type": "warmup", "run": i + 1})

    for i in range(runs):
        t0 = time.perf_counter_ns()
        try:
            call_target(target, spec["args"], spec["kwargs"])
        except Exception as exc:  # noqa: BLE001
            _worker_emit({"type": "error", "stage": "run",
                          "message": neutralize(repr(exc), 400)})
            return 1
        t1 = time.perf_counter_ns()
        _worker_emit({"type": "result", "run": i + 1, "ns": t1 - t0})

    extra = captured.getvalue()
    if extra:
        sys.stderr.write("[target stdout] " + neutralize(extra, 400) + "\n")
    return 0


def _read_worker_lines(proc, queue):
    """Reader thread: push decoded stdout lines onto a queue."""
    try:
        for line in iter(proc.stdout.readline, b""):
            queue.put(line.decode("utf-8", "replace").rstrip("\n"))
    finally:
        queue.put(None)  # stream closed


class WorkerSession(object):
    """One worker subprocess; the parent enforces deadlines per event."""

    def __init__(self, timeout):
        self.proc = subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), "_worker"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, cwd=os.getcwd())
        self.queue = Queue()
        threading.Thread(target=_read_worker_lines, args=(self.proc, self.queue),
                         daemon=True).start()

    def send(self, spec):
        try:
            self.proc.stdin.write(json.dumps(spec).encode("utf-8"))
            self.proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass

    def next_event(self, deadline):
        """Wait for the next event line until `deadline` (monotonic clock).
        Returns a dict, or None on stream end / timeout."""
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        try:
            line = self.queue.get(timeout=remaining)
        except Exception:  # noqa: BLE001 - queue.Empty plus races
            return None
        if line is None:
            return None
        try:
            return json.loads(line)
        except ValueError:
            return {"type": "garbage", "raw": line}

    def kill(self):
        try:
            self.proc.kill()
        except Exception:  # noqa: BLE001
            pass

    def finish(self):
        """Reap the process and keep a capped stderr tail for diagnostics."""
        try:
            tail = self.proc.stderr.read() or b""
        except Exception:  # noqa: BLE001
            tail = b""
        try:
            self.proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            self.proc.kill()
            self.proc.wait()
        self.stderr_tail = neutralize(tail.decode("utf-8", "replace"), 400)


def bench_function_variant(spec, runs, warmup, timeout, isolation):
    """Execute a function-mode variant. Returns
    {"samples_ms": [...], "probe": <canonical or None>, "error": None, ...}
    or the same with empty samples and an error dict. Per-run timeouts are
    enforced by killing the worker."""
    spec = dict(spec)
    spec["runs"], spec["warmup"], spec["probe"] = runs, warmup, True

    if isolation == "process":
        # Fresh interpreter per run: strongest isolation, module state resets.
        samples, probe, error = [], None, None
        for i in range(runs):
            single = dict(spec)
            single["runs"], single["warmup"] = 1, 0
            out = _spawn_single_worker(single, timeout)
            if out["error"]:
                error = out["error"]
                break
            samples.extend(out["samples_ms"])
            if out["probe"] is not None:
                probe = out["probe"]
        return {"samples_ms": samples, "probe": probe, "error": error,
                "worker_stderr": ""}

    session = WorkerSession(timeout)
    session.send(spec)
    samples, probe, error = [], None, None
    got_results = 0
    saw_event = False
    # The first event ("ready") covers worker start + module import.
    deadline = time.monotonic() + IMPORT_DEADLINE_GRACE
    while True:
        event = session.next_event(deadline)
        if event is None:
            if saw_event:
                error = {"stage": "timeout",
                         "message": "run exceeded %.2fs and the worker was killed "
                                    "(completed %d of %d timed runs)"
                                    % (timeout, got_results, runs)}
            else:
                error = {"stage": "spawn",
                         "message": "worker produced no output within %.0fs "
                                    "(import too slow or crashed at import)"
                                    % IMPORT_DEADLINE_GRACE}
            session.kill()
            break
        saw_event = True
        etype = event.get("type")
        if etype == "error":
            error = event
            break
        elif etype == "probe":
            probe = event.get("value")
        elif etype == "result":
            samples.append(event["ns"] / 1e6)
            got_results += 1
            if got_results >= runs:
                break
        # "ready"/"warmup" and unknown events carry no timing data.
        # After every event, the next one must arrive within the per-run
        # timeout - including the probe, so a hanging probe cannot hide
        # behind the import grace period.
        deadline = time.monotonic() + timeout
    session.finish()
    return {"samples_ms": samples, "probe": probe, "error": error,
            "worker_stderr": session.stderr_tail}


def _spawn_single_worker(spec, timeout):
    session = WorkerSession(timeout)
    session.send(spec)
    samples, probe, error = [], None, None
    deadline = time.monotonic() + IMPORT_DEADLINE_GRACE
    while True:
        event = session.next_event(deadline)
        if event is None:
            error = {"stage": "timeout",
                     "message": "run exceeded %.2fs and the worker was killed"
                                % timeout}
            session.kill()
            break
        etype = event.get("type")
        if etype == "error":
            error = event
            break
        elif etype == "probe":
            probe = event.get("value")
        elif etype == "result":
            samples.append(event["ns"] / 1e6)
            break
        deadline = time.monotonic() + timeout
    session.finish()
    return {"samples_ms": samples, "probe": probe, "error": error,
            "worker_stderr": session.stderr_tail}


# --------------------------------------------------------------------------
# CLI-mode measurement (no shell, capped capture, tempfile spooling)
# --------------------------------------------------------------------------

def _exec_cli_once(argv, timeout):
    """Run argv once without a shell, spooling stdout/stderr to temp files so
    a multi-gigabyte output cannot exhaust memory. Returns a dict with
    exit_code, stdout, stderr (capped), elapsed_ms - or an error dict."""
    with tempfile.TemporaryDirectory(prefix="benchproof-") as td:
        out_path = os.path.join(td, "out")
        err_path = os.path.join(td, "err")
        t0 = time.perf_counter_ns()
        try:
            with open(out_path, "wb") as fo, open(err_path, "wb") as fe:
                proc = subprocess.run(
                    argv, stdout=fo, stderr=fe, stdin=subprocess.DEVNULL,
                    timeout=timeout, shell=False)
            elapsed = (time.perf_counter_ns() - t0) / 1e6
            code = proc.returncode
        except subprocess.TimeoutExpired:
            return {"error": {"stage": "timeout",
                              "message": "command exceeded %.2fs and was terminated"
                                         % timeout}}
        except FileNotFoundError:
            return {"error": {"stage": "spawn",
                              "message": "executable not found: %s"
                                         % neutralize(argv[0], 200)}}
        except PermissionError:
            return {"error": {"stage": "spawn",
                              "message": "permission denied executing %s"
                                         % neutralize(argv[0], 200)}}
        with open(out_path, "rb") as fo:
            out = fo.read(CAP_OUTPUT_BYTES + 1)
        with open(err_path, "rb") as fe:
            err = fe.read(CAP_OUTPUT_BYTES + 1)
    truncated = len(out) > CAP_OUTPUT_BYTES or len(err) > CAP_OUTPUT_BYTES
    return {
        "exit_code": code,
        "stdout": out[:CAP_OUTPUT_BYTES].decode("utf-8", "replace"),
        "stderr": err[:CAP_OUTPUT_BYTES].decode("utf-8", "replace"),
        "elapsed_ms": elapsed,
        "truncated": truncated,
    }


def bench_cli_variant(spec, runs, warmup, timeout):
    """Execute a cli-mode variant. Same result shape as the function mode.
    The equivalence probe is one extra untimed execution. A command that
    exits non-zero is an error, not a timing result: benchmarking a
    failing command fairly is impossible."""
    argv = spec["argv"]
    for _ in range(warmup):
        r = _exec_cli_once(argv, timeout)
        if r.get("error"):
            return {"samples_ms": [], "probe": None, "error": r["error"]}
        if r["exit_code"] != 0:
            return {"samples_ms": [], "probe": None,
                    "error": {"stage": "exit",
                              "message": "warmup run exited %d" % r["exit_code"]}}
    probe = None
    r = _exec_cli_once(argv, timeout)
    if r.get("error"):
        return {"samples_ms": [], "probe": None, "error": r["error"]}
    if r["exit_code"] != 0:
        return {"samples_ms": [], "probe": None,
                "error": {"stage": "exit",
                          "message": "equivalence probe exited %d" % r["exit_code"]}}
    probe = {"exit_code": r["exit_code"], "stdout": r["stdout"],
             "stderr": r["stderr"], "truncated": r["truncated"]}
    samples = []
    for _ in range(runs):
        r = _exec_cli_once(argv, timeout)
        if r.get("error"):
            return {"samples_ms": samples, "probe": probe, "error": r["error"]}
        if r["exit_code"] != 0:
            return {"samples_ms": samples, "probe": probe,
                    "error": {"stage": "exit",
                              "message": "timed run exited %d" % r["exit_code"]}}
        samples.append(r["elapsed_ms"])
    return {"samples_ms": samples, "probe": probe, "error": None}


def bench_variant(spec, runs, warmup, timeout, isolation):
    if spec["kind"] == "function":
        return bench_function_variant(spec, runs, warmup, timeout, isolation)
    return bench_cli_variant(spec, runs, warmup, timeout)


# --------------------------------------------------------------------------
# Equivalence evaluation
# --------------------------------------------------------------------------

def compile_normalizer(pattern):
    if not pattern:
        return None
    if len(pattern) > PATTERN_LEN_LIMIT:
        raise UsageError("--normalize-regex longer than %d chars" % PATTERN_LEN_LIMIT)
    try:
        return re.compile(pattern)
    except re.error as exc:
        raise UsageError("--normalize-regex does not compile: %s"
                         % neutralize(str(exc), 200))


def apply_normalizer(norm, text, cap=CAP_OUTPUT_BYTES):
    if norm is None or not text:
        return text
    if len(text) > cap:
        text = text[:cap]
    return norm.sub("", text)


def evaluate_equivalence(base_result, cand_result, eq_mode, float_tol, norm):
    """Compare the two equivalence probes. Returns (state, detail) where
    state is 'verified', 'failed' or 'ignored'."""
    if eq_mode == "ignore":
        return "ignored", \
            "equivalence checking disabled with --eq-mode ignore; a timing " \
            "difference here is NOT evidence of an optimization"
    bp, cp = base_result.get("probe"), cand_result.get("probe")
    if bp is None or cp is None:
        return "failed", "one variant produced no probe output (it failed to run)"
    if base_result["spec"]["kind"] == "cli":
        if bp["exit_code"] != cp["exit_code"]:
            return "failed", "exit codes differ: %d vs %d" % (bp["exit_code"],
                                                              cp["exit_code"])
        bo = apply_normalizer(norm, bp["stdout"])
        co = apply_normalizer(norm, cp["stdout"])
        if bo != co:
            return "failed", "stdout differs after normalization (excerpt: %s vs %s)" % (
                neutralize(bo[:120], 200), neutralize(co[:120], 200))
        if eq_mode == "strict":
            be = apply_normalizer(norm, bp["stderr"])
            ce = apply_normalizer(norm, cp["stderr"])
            if be != ce:
                return "failed", "stderr differs after normalization"
        return "verified", "exit code + stdout%s compared after normalization" % (
            " + stderr" if eq_mode == "strict" else "")
    ok, where = canonical_equal(bp, cp, float_tol)
    if ok:
        return "verified", "return values compared with relative float tolerance %g" % float_tol
    return "failed", "return values differ (%s)" % neutralize(where, 200)


# --------------------------------------------------------------------------
# Environment fingerprint and reports
# --------------------------------------------------------------------------

def environment_fingerprint(seed):
    """Deliberately excludes hostnames, usernames, env vars and absolute
    paths - reports must be safe to paste into a pull request."""
    return {
        "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "python": platform.python_version(),
        "system": platform.system(),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count(),
        "workdir": os.path.basename(os.getcwd()) or ".",
        "seed": seed,
    }


def fmt_ms(x):
    if x is None:
        return "-"
    if x >= 1000:
        return "%.1f ms" % x
    if x >= 1:
        return "%.3f ms" % x
    return "%.1f us" % (x * 1000.0)


STAT_KEYS = ("n", "median", "mean", "stdev", "mad", "iqr", "min", "p05",
             "p95", "max")


def build_report(kind, payload):
    if kind == "json":
        return json.dumps(payload, indent=2, sort_keys=True, default=str)

    lines = []
    add = lines.append
    env = payload["environment"]
    env_line = "generated %s | python %s | %s/%s | %d cpus | seed %s" % (
        env["generated_utc"], env["python"], env["system"], env["machine"],
        env["cpu_count"] or 0, env["seed"])

    if kind == "markdown":
        add("# benchproof %s report" % payload["mode"])
        add("")
        add("- " + env_line)
        if payload["mode"] == "compare":
            add("- baseline: %s" % md_span(payload["baseline_display"]))
            add("- candidate: %s" % md_span(payload["candidate_display"]))
        else:
            add("- target: %s" % md_span(payload["target_display"]))
        add("- runs: %d (+%d warmup, discarded) | timeout %.2fs | isolation %s" % (
            payload["runs"], payload["warmup"], payload["timeout"],
            payload["isolation"]))
        add("")
        if payload["mode"] == "compare":
            eq = payload["equivalence"]
            state_word = {"verified": "VERIFIED", "failed": "FAILED",
                          "ignored": "NOT CHECKED"}[eq["state"]]
            add("## Equivalence gate")
            add("")
            add("- %s - %s" % (state_word, neutralize(eq["detail"], 300)))
            add("")
        add("## Timing")
        add("")
        if payload["mode"] == "compare":
            bs, cs = payload["baseline"], payload["candidate"]
            if bs is None or cs is None:
                add("- a variant failed before any timed run: "
                    "no timing table is shown")
            else:
                add("| metric | baseline | candidate |")
                add("| --- | --- | --- |")
                for key in STAT_KEYS:
                    bval = bs[key] if key == "n" else fmt_ms(bs[key])
                    cval = cs[key] if key == "n" else fmt_ms(cs[key])
                    add("| %s | %s | %s |" % (key, bval, cval))
                add("")
                for side, s in (("baseline", bs), ("candidate", cs)):
                    for out in s.get("outliers", []):
                        add("- outlier (%s run %d): %s [%s] - disclosed, "
                            "not removed" % (side, out["run"],
                                             fmt_ms(out["ms"]), out["side"]))
            add("")
            add("## Verdict")
            add("")
            v = payload["verdict"]
            add("**%s** - %s" % (v["verdict"], neutralize(v["detail"], 300)))
            add("")
            if payload.get("ratio_ci"):
                lo, hi, point = payload["ratio_ci"]
                add("- ratio candidate/baseline (median point estimate): %.3f" % point)
                add("- 95%% CI (bootstrap, %d resamples, seed %s): [%.3f, %.3f]" % (
                    payload.get("bootstrap_resamples", BOOTSTRAP_RESAMPLES),
                    env["seed"], lo, hi))
            if payload["equivalence"]["state"] == "verified":
                add("")
                add("## Claim template (copy verbatim)")
                add("")
                add("> %s" % neutralize(payload["claim_template"], 600))
        else:
            s = payload["target"]
            if s is None:
                add("- no timing data: the variant failed before any timed run")
            else:
                for key in STAT_KEYS:
                    val = s[key] if key == "n" else fmt_ms(s[key])
                    add("- %s: %s" % (key, val))
                for out in s.get("outliers", []):
                    add("- outlier (run %d): %s [%s] - disclosed, not removed" % (
                        out["run"], fmt_ms(out["ms"]), out["side"]))
        if payload.get("error_notes"):
            add("")
            add("## Errors")
            add("")
            for note in payload["error_notes"]:
                add("- %s" % neutralize(note, 300))
        add("")
        return "\n".join(lines)

    # plain text
    add("benchproof %s report" % payload["mode"])
    add(env_line)
    if payload["mode"] == "compare":
        add("baseline : %s" % neutralize(payload["baseline_display"], 300))
        add("candidate: %s" % neutralize(payload["candidate_display"], 300))
    else:
        add("target: %s" % neutralize(payload["target_display"], 300))
    add("runs: %d (+%d warmup) | timeout %.2fs | isolation %s" % (
        payload["runs"], payload["warmup"], payload["timeout"],
        payload["isolation"]))
    if payload["mode"] == "compare":
        eq = payload["equivalence"]
        eq_word = {"verified": "VERIFIED", "failed": "FAILED",
                   "ignored": "NOT CHECKED"}[eq["state"]]
        add("equivalence: %s - %s" % (eq_word, neutralize(eq["detail"], 300)))
        for label, s in (("baseline", payload["baseline"]),
                         ("candidate", payload["candidate"])):
            if s is None:
                add("%s: no timing data - the variant failed before any "
                    "timed run" % label)
                continue
            add("%s: n=%s median=%s mean=%s stdev=%s mad=%s min=%s max=%s" % (
                label, s["n"], fmt_ms(s["median"]), fmt_ms(s["mean"]),
                fmt_ms(s["stdev"]), fmt_ms(s["mad"]), fmt_ms(s["min"]),
                fmt_ms(s["max"])))
            for out in s.get("outliers", []):
                add("  outlier run %d: %s [%s]" % (out["run"], fmt_ms(out["ms"]),
                                                   out["side"]))
        v = payload["verdict"]
        add("verdict: %s - %s" % (v["verdict"], neutralize(v["detail"], 300)))
        if payload.get("ratio_ci"):
            lo, hi, point = payload["ratio_ci"]
            add("ratio (candidate/baseline median): %.3f | 95%% CI [%.3f, %.3f]"
                % (point, lo, hi))
        add("claim template: %s" % neutralize(payload["claim_template"], 600))
    else:
        s = payload["target"]
        if s is None:
            add("no timing data: the variant failed before any timed run")
        else:
            add("n=%s median=%s mean=%s stdev=%s mad=%s min=%s max=%s" % (
                s["n"], fmt_ms(s["median"]), fmt_ms(s["mean"]),
                fmt_ms(s["stdev"]), fmt_ms(s["mad"]), fmt_ms(s["min"]),
                fmt_ms(s["max"])))
    for note in payload.get("error_notes", []):
        add("error: %s" % neutralize(note, 300))
    return "\n".join(lines)


def make_claim_template(base_sum, cand_sum, ci, eq_state, runs):
    """The sentence an agent may copy into a PR. When equivalence was not
    verified the template must say so - a timing delta alone is not a
    speedup claim."""
    if base_sum is None or cand_sum is None:
        return "No claim can be made: a variant failed to run."
    if eq_state != "verified":
        return ("Timing only: candidate measured %s relative to baseline over "
                "%d runs. Equivalence was NOT verified, so this is NOT "
                "evidence of an optimization."
                % (speedup_phrase(base_sum, cand_sum), runs))
    if ci is None:
        return ("The candidate measured %s than the baseline (median of %d "
                "runs), but no confidence interval could be computed."
                % (speedup_phrase(base_sum, cand_sum), runs))
    lo, hi, point = ci
    if point is not None and point < 1.0:
        return ("The candidate is %.2fx faster than the baseline (median of "
                "%d runs, 95%% CI [%.2fx, %.2fx], outputs verified equivalent)."
                % (1.0 / point, runs, 1.0 / hi, 1.0 / lo))
    if point is not None and point > 1.0:
        return ("The candidate is %.2fx slower than the baseline (median of "
                "%d runs, 95%% CI [%.2fx, %.2fx], outputs verified equivalent)."
                % (point, runs, lo, hi))
    return ("The candidate shows no statistically significant difference "
            "from the baseline (median of %d runs, 95%% CI crosses 1.0, "
            "outputs verified equivalent)." % runs)


# --------------------------------------------------------------------------
# Output path handling
# --------------------------------------------------------------------------

def prepare_out_path(path):
    """Validate the --out path: refuse NUL bytes, directories, and refuse to
    auto-create parent directories outside the current working directory."""
    if not path:
        raise UsageError("empty --out path")
    if "\x00" in path:
        raise UsageError("--out contains a NUL byte")
    target = os.path.abspath(path)
    if os.path.isdir(target):
        raise UsageError("--out points at an existing directory: %s"
                         % neutralize(path, 200))
    parent = os.path.dirname(target)
    if not os.path.isdir(parent):
        cwd = os.getcwd()
        try:
            parent_rel = os.path.relpath(parent, cwd)
        except ValueError:
            parent_rel = ".."
        if parent_rel == ".." or parent_rel.startswith(".." + os.sep):
            raise UsageError(
                "--out parent directory does not exist and is outside the "
                "working directory; create it first: %s" % neutralize(path, 200))
        os.makedirs(parent, exist_ok=True)
    elif os.path.exists(target) and not os.path.isfile(target):
        raise UsageError("--out points at a non-file: %s" % neutralize(path, 200))
    return target


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------

def _validate_common(runs, warmup, timeout):
    if not (MIN_RUNS <= runs <= MAX_RUNS):
        raise UsageError("--runs must be between %d and %d" % (MIN_RUNS, MAX_RUNS))
    if not (MIN_WARMUP <= warmup <= MAX_WARMUP):
        raise UsageError("--warmup must be between %d and %d" % (MIN_WARMUP, MAX_WARMUP))
    if not (MIN_TIMEOUT <= timeout <= MAX_TIMEOUT):
        raise UsageError("--timeout must be between %.2f and %.0f seconds"
                         % (MIN_TIMEOUT, MAX_TIMEOUT))


def _validate_compare(eq_mode, eq_float_tol, gate, min_speedup):
    if eq_mode not in ("strict", "loose", "ignore"):
        raise UsageError("--eq-mode must be strict, loose or ignore")
    if not (0.0 <= eq_float_tol <= 1.0):
        raise UsageError("--eq-float-tol must be within [0, 1]")
    if eq_mode == "ignore" and not os.environ.get("BENCHPROOF_ALLOW_UNEQUIVALENT"):
        raise UsageError(
            "--eq-mode ignore requires BENCHPROOF_ALLOW_UNEQUIVALENT=1 in the "
            "environment: skipping the equivalence gate must be a conscious decision")
    if gate == "faster" and min_speedup <= 1.0:
        raise UsageError("--min-speedup must be greater than 1.0 for a faster gate")


def _error_text(result):
    err = result.get("error") or {}
    return "%s error: %s" % (err.get("stage", "?"), err.get("message", "?"))


def _spec_from_args(args, prefix):
    """prefix is "" (run) or "baseline_"/"candidate_" (compare)."""
    module = getattr(args, prefix + "module", None)
    function = getattr(args, prefix + "function", None)
    cmd = getattr(args, prefix + "cmd", None)
    flag = (prefix.rstrip("_") + "-") if prefix else ""
    if cmd:
        if module or function:
            raise UsageError("pass either --%scmd or --%smodule/--%sfunction, "
                             "not both" % (flag, flag, flag))
        return parse_cli_spec(cmd)
    return parse_function_spec(module, function, args.args_json, args.kwargs_json)


def cmd_run(args):
    _validate_common(args.runs, args.warmup, args.timeout)
    spec = _spec_from_args(args, prefix="")
    result = bench_variant(spec, args.runs, args.warmup, args.timeout,
                           args.isolation)
    payload = {
        "mode": "run",
        "environment": environment_fingerprint(args.seed),
        "target_display": spec_display(spec),
        "runs": args.runs,
        "warmup": args.warmup,
        "timeout": args.timeout,
        "isolation": args.isolation,
        "target": summarize(result["samples_ms"]) if result["samples_ms"] else None,
        "completed_runs": len(result["samples_ms"]),
        "error_notes": [],
    }
    exit_code = 0
    if result["error"]:
        # Any error - even with partial samples - means the measurement
        # failed; exiting 0 here would be a false success message.
        payload["error_notes"].append(_error_text(result))
        exit_code = 1
    _emit(args, payload)
    return exit_code


def cmd_compare(args):
    _validate_common(args.runs, args.warmup, args.timeout)
    _validate_compare(args.eq_mode, args.eq_float_tol, args.gate, args.min_speedup)
    base_spec = _spec_from_args(args, prefix="baseline_")
    cand_spec = _spec_from_args(args, prefix="candidate_")
    norm = compile_normalizer(args.normalize_regex)

    base_result = bench_variant(base_spec, args.runs, args.warmup, args.timeout,
                                args.isolation)
    cand_result = bench_variant(cand_spec, args.runs, args.warmup, args.timeout,
                                args.isolation)
    base_result["spec"] = base_spec
    cand_result["spec"] = cand_spec

    eq_state, eq_detail = evaluate_equivalence(
        base_result, cand_result, args.eq_mode, args.eq_float_tol, norm)

    base_sum = summarize(base_result["samples_ms"]) if base_result["samples_ms"] else None
    cand_sum = summarize(cand_result["samples_ms"]) if cand_result["samples_ms"] else None
    ci = None
    if base_sum and cand_sum:
        ci = ratio_ci(base_result["samples_ms"], cand_result["samples_ms"], args.seed)

    if base_result["error"] is not None:
        # Even with partial samples, a variant that errored cannot support
        # a FASTER/SLOWER verdict - that would be a false success message.
        verdict, detail = VERDICT_BASELINE_ERROR, _error_text(base_result)
    elif cand_result["error"] is not None:
        verdict, detail = VERDICT_CANDIDATE_ERROR, _error_text(cand_result)
    elif base_sum is None:
        verdict, detail = VERDICT_BASELINE_ERROR, _error_text(base_result)
    elif cand_sum is None:
        verdict, detail = VERDICT_CANDIDATE_ERROR, _error_text(cand_result)
    else:
        verdict, detail = decide_verdict(eq_state, base_sum, cand_sum, ci)

    payload = {
        "mode": "compare",
        "environment": environment_fingerprint(args.seed),
        "baseline_display": spec_display(base_spec),
        "candidate_display": spec_display(cand_spec),
        "runs": args.runs,
        "warmup": args.warmup,
        "timeout": args.timeout,
        "isolation": args.isolation,
        "equivalence": {"state": eq_state, "detail": eq_detail},
        "baseline": base_sum,
        "candidate": cand_sum,
        "ratio_ci": list(ci) if ci else None,
        "bootstrap_resamples": BOOTSTRAP_RESAMPLES,
        "verdict": {"verdict": verdict, "detail": detail},
        "error_notes": [],
    }
    for label, r in (("baseline", base_result), ("candidate", cand_result)):
        if r.get("error"):
            payload["error_notes"].append("%s %s" % (label, _error_text(r)))
        if r.get("worker_stderr"):
            payload["error_notes"].append(
                "%s worker stderr: %s" % (label, r["worker_stderr"]))

    payload["claim_template"] = make_claim_template(
        base_sum, cand_sum, ci, eq_state,
        min(len(base_result["samples_ms"]), len(cand_result["samples_ms"])))

    exit_code = _compare_exit_code(verdict, args, ci)
    _emit(args, payload)
    return exit_code


def _compare_exit_code(verdict, args, ci):
    """0 = measurement completed (and gate, if any, passed).
    1 = gate failed / equivalence failed / variant error.
    3 = measurement inconclusive."""
    if verdict in (VERDICT_BASELINE_ERROR, VERDICT_CANDIDATE_ERROR,
                   VERDICT_EQUIV_FAILED):
        return 1
    if verdict == VERDICT_INCONCLUSIVE:
        return 3
    if args.gate == "faster":
        if verdict != VERDICT_FASTER:
            return 1
        if not ci:
            return 1
        lo, hi, point = ci
        # point = median_candidate / median_baseline; speedup is its inverse.
        if point is None or point <= 0 or (1.0 / point) < args.min_speedup:
            return 1
    return 0


def _emit(args, payload):
    text = build_report(args.format, payload)
    if args.out:
        out_path = prepare_out_path(args.out)
        try:
            with open(out_path, "w", encoding="utf-8") as fh:
                fh.write(text)
                fh.write("\n")
        except OSError as exc:
            sys.stderr.write("benchproof: cannot write --out %s: %s\n"
                             % (neutralize(args.out, 200),
                                neutralize(str(exc), 200)))
            sys.exit(2)
        if args.format != "json":
            print(text)
        print("report written to %s" % neutralize(args.out, 200))
    else:
        print(text)


def cmd_selftest():
    """Engine sanity checks: statistics, bootstrap determinism, equivalence
    walker, input validation, escaping, path safety, and a real timing
    round-trip through worker subprocesses. Exits 0 only if all hold."""
    failures = []

    def check(name, ok):
        print("%-58s %s" % (name, "ok" if ok else "FAIL"))
        if not ok:
            failures.append(name)

    s = summarize([1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0])
    check("summarize: median of 1..10 is 5.5", abs(s["median"] - 5.5) < 1e-12)
    check("summarize: MAD of 1..10 is 2.5", abs(s["mad"] - 2.5) < 1e-12)
    check("summarize: outliers list is present and a list",
          isinstance(s["outliers"], list))

    base = [5.0] * 12 + [4.8, 5.2]
    cand = [2.5] * 12 + [2.4, 2.6]
    ci1 = ratio_ci(base, cand, DEFAULT_SEED)
    ci2 = ratio_ci(base, cand, DEFAULT_SEED)
    check("bootstrap: seeded CI is deterministic", ci1 == ci2)
    check("bootstrap: separated samples give CI below 1.0",
          ci1 is not None and ci1[1] < 1.0)
    ci3 = ratio_ci(base, list(base), DEFAULT_SEED)
    check("bootstrap: identical samples give CI crossing 1.0",
          ci3 is not None and ci3[0] <= 1.0 <= ci3[1])

    a = {"x": 1.0000000001, "y": [1, "two", {"z": 3.0}], "s": "a`b"}
    b = {"x": 1.0, "y": [1, "two", {"z": 3.0000000001}], "s": "a`b"}
    ok, _ = canonical_equal(a, b, 1e-6)
    check("equivalence: floats within tolerance are equal", ok)
    ok, _ = canonical_equal(a, {"x": 1.0, "y": [1, "two", {"z": 3.1}], "s": "a`b"}, 1e-6)
    check("equivalence: floats beyond tolerance differ", not ok)
    ok, _ = canonical_equal(canonicalize(float("nan")),
                            canonicalize(float("nan")), 1e-6)
    check("equivalence: NaN equals NaN", ok)

    for bad in ("a..b", "../evil", "mod[0]", "x=y", "has space", "semi;colon"):
        check("validation: module %r rejected" % bad[:24], not MODULE_RE.match(bad))
    # "os.system" is a syntactically valid module path and is ACCEPTED by the
    # regex; it is safe because import_module("os.system") cannot resolve.
    # The dangerous surface is the attribute path, which must never accept
    # call syntax or operators.
    for bad in ("system('x')", "system;ls", "a b", "x=y", "1start"):
        check("validation: attr %r rejected" % bad[:24], not ATTR_RE.match(bad))
    check("validation: module 'pkg.sub.mod' accepted",
          bool(MODULE_RE.match("pkg.sub.mod")))
    check("validation: attr 'Class.method' accepted",
          bool(ATTR_RE.match("Class.method")))

    check("escaping: backticks neutralized", "`" not in neutralize("a`b`c"))
    check("escaping: ANSI escape neutralized", "\\x1b" in neutralize("x\x1b[31mred"))

    try:
        prepare_out_path(os.path.join("..", "no-such-parent", "escape.json"))
        refused = False
    except UsageError:
        refused = True
    check("paths: parent creation outside cwd refused", refused)

    spec = {"kind": "function", "module": "math", "function": "hypot",
            "args": [3, 4], "kwargs": {}}
    r = bench_function_variant(spec, runs=3, warmup=1, timeout=10.0,
                               isolation="inproc")
    check("worker: 3 runs completed", len(r["samples_ms"]) == 3)
    check("worker: probe value is 5", r["probe"] == 5)
    check("worker: timings are positive and sane",
          all(0.000001 < x < 1000.0 for x in r["samples_ms"]))

    r2 = bench_function_variant(spec, runs=2, warmup=0, timeout=10.0,
                                isolation="process")
    check("worker: process isolation completes", len(r2["samples_ms"]) == 2)

    print()
    if failures:
        print("SELFTEST FAILED: %d check(s): %s" % (len(failures),
                                                    ", ".join(failures)))
        return 1
    print("selftest passed: engine is sane on this machine")
    return 0


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _spec_args(sp, prefix, with_payload):
    """prefix is "" (run) or "baseline_"/"candidate_" (compare); the flags
    use dashes (--baseline-module), argparse dest uses underscores."""
    dash = (prefix.rstrip("_") + "-") if prefix else ""
    for name, helptext in (("module", "dotted module path of the target function"),
                           ("function", "dotted attribute path of the target function"),
                           ("cmd", "command line for this variant (executed "
                                   "without a shell)")):
        sp.add_argument("--%s%s" % (dash, name), dest=prefix + name,
                        default=None, help=helptext)
    if with_payload:
        sp.add_argument("--args-json", default="[]",
                        help="JSON array of positional arguments")
        sp.add_argument("--kwargs-json", default="{}",
                        help="JSON object of keyword arguments")


def build_parser():
    p = argparse.ArgumentParser(
        prog="benchproof",
        description="Honest benchmark harness for AI agents: verify outputs, "
                    "time both variants, report a statistically defensible "
                    "verdict. Exit codes: 0 completed, 1 failed gate or "
                    "equivalence, 2 usage error, 3 inconclusive measurement.")
    p.add_argument("--version", action="version", version="benchproof " + VERSION)
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp):
        sp.add_argument("--runs", type=int, default=30,
                        help="timed runs per variant (default 30, max %d)" % MAX_RUNS)
        sp.add_argument("--warmup", type=int, default=3,
                        help="warmup runs discarded before timing (default 3)")
        sp.add_argument("--timeout", type=float, default=30.0,
                        help="per-run timeout in seconds (default 30)")
        sp.add_argument("--isolation", choices=("inproc", "process"),
                        default="inproc",
                        help="inproc: one worker process per variant (realistic "
                             "module state). process: fresh interpreter per run.")
        sp.add_argument("--seed", type=int, default=DEFAULT_SEED,
                        help="seed for the bootstrap analysis (default %d)"
                             % DEFAULT_SEED)
        sp.add_argument("--format", choices=("text", "markdown", "json"),
                        default="text")
        sp.add_argument("--out", default=None,
                        help="also write the report to this file")
        sp.add_argument("--normalize-regex", default=None,
                        help="regex stripped from CLI outputs before "
                             "equivalence comparison (e.g. volatile timestamps)")

    run = sub.add_parser("run", help="measure one variant (no verdict)")
    common(run)
    _spec_args(run, prefix="", with_payload=True)

    cmp_ = sub.add_parser(
        "compare", help="equivalence gate + honest verdict for two variants")
    common(cmp_)
    _spec_args(cmp_, prefix="baseline_", with_payload=False)
    _spec_args(cmp_, prefix="candidate_", with_payload=False)
    cmp_.add_argument("--args-json", default="[]",
                      help="JSON array passed to BOTH function variants")
    cmp_.add_argument("--kwargs-json", default="{}",
                      help="JSON object passed to BOTH function variants")
    cmp_.add_argument("--eq-mode", choices=("strict", "loose", "ignore"),
                      default="strict",
                      help="strict: exit+stdout+stderr. loose: exit+stdout. "
                           "ignore: skip the gate (requires "
                           "BENCHPROOF_ALLOW_UNEQUIVALENT=1)")
    cmp_.add_argument("--eq-float-tol", type=float, default=1e-9,
                      help="relative float tolerance for function results "
                           "(default 1e-9)")
    cmp_.add_argument("--gate", choices=("none", "faster"), default="none",
                      help="CI gate: exit 1 unless the verdict is FASTER by "
                           "at least --min-speedup")
    cmp_.add_argument("--min-speedup", type=float, default=1.05,
                      help="minimum speedup for --gate faster (default 1.05x)")

    sub.add_parser("selftest",
                   help="verify the engine itself on this machine (no options)")
    sub.add_parser("_worker", help=argparse.SUPPRESS)
    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "_worker":
        return _worker_main()
    if args.command == "selftest":
        return cmd_selftest()
    if args.command == "run":
        return cmd_run(args)
    if args.command == "compare":
        return cmd_compare(args)
    parser.error("unknown command")
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except UsageError as exc:
        sys.stderr.write("benchproof: %s\n" % exc)
        sys.exit(2)
