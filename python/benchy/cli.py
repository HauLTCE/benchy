"""Command-line interface for benchy.

Exit codes:
  0 = pass / ok / improvement / inconclusive (and `demo` always exits 0)
  1 = regression / failed --expect-faster / benchmarked command failure / `doctor --strict` on UNSTABLE
  2 = CLI usage, git, or configuration error
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from benchy import __version__
from benchy.demo import run_demo
from benchy.doctor import run_doctor
from benchy.git_ops import GitOperationError, bisect_performance, compare_git_refs, get_current_sha
from benchy.reporter import (
    append_history,
    export_csv,
    format_compare_markdown,
    format_compare_terminal,
    format_diff_markdown,
    format_diff_terminal,
    format_doctor_terminal,
    format_run_markdown,
    format_run_terminal,
    render_svg_badge,
)
from benchy.runner import BenchmarkCommandError, RunOptions, run_benchmark, run_interleaved
from benchy.stats import compare_samples, estimate_complexity

_PARAM_FORBIDDEN_RE = re.compile(r"[;|&`$\n\r]")
_DIFF_LABEL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*$")
_ENV_VAR_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")


def _add_common_run_flags(parser: argparse.ArgumentParser, *, include_exports: bool = True) -> None:
    parser.add_argument("--runs", type=int, default=10, help="Measured iterations (default: 10).")
    parser.add_argument("--warmup", type=int, default=2, help="Warmup iterations (default: 2).")
    parser.add_argument("--timeout", type=float, default=None, help="Per-run timeout in seconds.")
    parser.add_argument("--prepare", type=str, default=None, help="Hook command run before each sample.")
    parser.add_argument("--stdin", type=str, default=None, help="File path piped into command stdin.")
    parser.add_argument("--ops", type=int, default=None, help="Operations per run for ops/s & ns/op.")
    parser.add_argument("--metric-regex", type=str, default=None, help="Regex extracting custom numeric metric from stdout.")
    parser.add_argument("--track-size", type=str, default=None, help="Track file size in bytes after each run.")
    parser.add_argument("--ignore-failure", action="store_true", help="Do not abort on non-zero command exit.")
    parser.add_argument("--auto", action="store_true", help="Stop early once 95%% CI stabilizes.")
    parser.add_argument("--max-runs", type=int, default=40, help="Upper bound when --auto is enabled.")
    parser.add_argument("--target-ci", type=float, default=3.0, help="Target relative CI half-width %% for --auto.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit machine-readable JSON.")
    parser.add_argument("--format", choices=["terminal", "markdown", "pr", "json"], default="terminal", help="Output format.")
    if include_exports:
        parser.add_argument("--export-csv", type=str, default=None, help="Write raw per-sample CSV to path.")
        parser.add_argument("--badge", type=str, default=None, help="Write SVG performance badge to path.")


def _add_gate_flags(parser: argparse.ArgumentParser, *, include_expect_faster: bool = True) -> None:
    parser.add_argument("--threshold", type=float, default=5.0, help="Regression/improvement threshold %% (default: 5.0).")
    parser.add_argument("--alpha", type=float, default=0.05, help="Statistical significance alpha (default: 0.05).")
    if include_expect_faster:
        parser.add_argument("--expect-faster", type=float, default=None, help="Require statistically significant speedup >= N%%.")
    parser.add_argument("--max-mem-increase", type=float, default=None, help="Fail if peak RSS increases above N%%.")
    parser.add_argument("--max-size-increase", type=float, default=None, help="Fail if --track-size grows above N%%.")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="benchy",
        description="Zero-dependency micro-benchmark, git comparator, performance bisector, and CI regression gate.",
    )
    parser.add_argument("--version", action="version", version=f"benchy {__version__}")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    # run
    p_run = sub.add_parser("run", help="Benchmark a single command (supports --param sweeps).")
    p_run.add_argument("--cmd", required=True, help="Shell command to benchmark.")
    p_run.add_argument("--label", default="run", help="Label for this benchmark.")
    p_run.add_argument("--param", default=None, help="Parameterized sweep, e.g. n=100,1000,10000.")
    p_run.add_argument("--save-baseline", default=None, help="Save benchmark result as JSON baseline.")
    p_run.add_argument("--history", default=None, help="Append run to JSONL history file for sparklines.")
    _add_common_run_flags(p_run)

    # compare
    p_cmp = sub.add_parser("compare", help="Compare two git refs using isolated worktrees and interleaved A/B runs.")
    p_cmp.add_argument("ref_a", help="Baseline git ref (branch, tag, or commit).")
    p_cmp.add_argument("ref_b", help="Candidate git ref (branch, tag, or commit).")
    p_cmp.add_argument("--cmd", required=True, help="Shell command to benchmark in both worktrees.")
    p_cmp.add_argument("--repo", default=".", help="Path inside git repository (default: .).")
    p_cmp.add_argument("--setup", default=None, help="One-time build/setup command per worktree.")
    _add_common_run_flags(p_cmp)
    _add_gate_flags(p_cmp)

    # diff
    p_diff = sub.add_parser("diff", help="Compare 2 or more commands side-by-side without git.")
    p_diff.add_argument("--cmd", action="append", required=True, help="Command (repeatable; optional label=cmd syntax).")
    _add_common_run_flags(p_diff)
    _add_gate_flags(p_diff)

    # check
    p_chk = sub.add_parser("check", help="Compare live benchmark against a saved JSON baseline.")
    p_chk.add_argument("--baseline", required=True, help="Path to baseline JSON saved via `benchy run --save-baseline`.")
    p_chk.add_argument("--cmd", required=True, help="Shell command to benchmark.")
    p_chk.add_argument("--label", default="candidate", help="Label for candidate run.")
    _add_common_run_flags(p_chk)
    _add_gate_flags(p_chk)

    # bisect
    p_bis = sub.add_parser("bisect", help="Binary-search git history to find the commit causing a slowdown.")
    p_bis.add_argument("good_ref", help="Known fast git ref.")
    p_bis.add_argument("bad_ref", help="Known slow git ref.")
    p_bis.add_argument("--cmd", required=True, help="Shell command to benchmark.")
    p_bis.add_argument("--repo", default=".", help="Path inside git repository (default: .).")
    p_bis.add_argument("--setup", default=None, help="One-time build/setup command per worktree.")
    _add_common_run_flags(p_bis, include_exports=False)
    _add_gate_flags(p_bis, include_expect_faster=False)

    # suite
    p_suite = sub.add_parser("suite", help="Run a benchy.json benchmark suite.")
    p_suite.add_argument("config_pos", nargs="?", default=None, help="Optional path to benchy.json suite config.")
    p_suite.add_argument("--config", default=None, help="Path to benchy.json suite config.")
    p_suite.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    p_suite.add_argument("--format", choices=["terminal", "markdown", "pr", "json"], default="terminal", help="Output format.")
    p_suite.add_argument("--export-csv", type=str, default=None, help="Write raw per-sample CSV to path.")

    # doctor
    p_doc = sub.add_parser("doctor", help="Check system load, CPU governor, and debug env flags.")
    p_doc.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    p_doc.add_argument("--strict", action="store_true", help="Exit 1 when environment readiness is UNSTABLE.")

    # demo
    p_demo = sub.add_parser("demo", help="Run a self-contained fast-vs-regressed git demo.")
    p_demo.add_argument("--runs", type=int, default=8, help="Measured iterations for demo.")
    p_demo.add_argument("--warmup", type=int, default=1, help="Warmup iterations for demo.")
    p_demo.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")

    return parser


def _validate_run_and_gate_args(args: argparse.Namespace) -> None:
    if hasattr(args, "runs") and args.runs < 1:
        raise ValueError("--runs must be >= 1.")
    if hasattr(args, "warmup") and args.warmup < 0:
        raise ValueError("--warmup must be >= 0.")
    if getattr(args, "timeout", None) is not None and (
        not math.isfinite(args.timeout) or args.timeout <= 0.0
    ):
        raise ValueError("--timeout must be a positive finite number > 0.")
    if getattr(args, "ops", None) is not None and args.ops < 1:
        raise ValueError("--ops must be >= 1.")
    if getattr(args, "max_runs", None) is not None and args.max_runs < 1:
        raise ValueError("--max-runs must be >= 1.")
    if getattr(args, "target_ci", None) is not None and (
        not math.isfinite(args.target_ci) or args.target_ci <= 0.0
    ):
        raise ValueError("--target-ci must be a positive finite number > 0.")
    if getattr(args, "threshold", None) is not None and (
        not math.isfinite(args.threshold) or args.threshold < 0.0
    ):
        raise ValueError("--threshold must be a finite number >= 0.")
    if getattr(args, "alpha", None) is not None and (
        not math.isfinite(args.alpha) or args.alpha <= 0.0 or args.alpha >= 1.0
    ):
        raise ValueError("--alpha must be between 0 and 1 (exclusive).")
    if getattr(args, "expect_faster", None) is not None and (
        not math.isfinite(args.expect_faster) or args.expect_faster <= 0.0
    ):
        raise ValueError("--expect-faster must be a positive finite number > 0.")
    if getattr(args, "max_mem_increase", None) is not None and (
        not math.isfinite(args.max_mem_increase) or args.max_mem_increase < 0.0
    ):
        raise ValueError("--max-mem-increase must be a finite number >= 0.")
    if getattr(args, "max_size_increase", None) is not None and (
        not math.isfinite(args.max_size_increase) or args.max_size_increase < 0.0
    ):
        raise ValueError("--max-size-increase must be a finite number >= 0.")


def _options_from_args(args: argparse.Namespace) -> RunOptions:
    _validate_run_and_gate_args(args)
    stdin_bytes: bytes | None = None
    if getattr(args, "stdin", None):
        p = Path(args.stdin)
        if not p.is_file():
            raise ValueError(f"Stdin file not found: {args.stdin}")
        try:
            stdin_bytes = p.read_bytes()
        except OSError as exc:
            raise ValueError(f"Failed to read stdin file '{args.stdin}': {exc}") from exc
    return RunOptions(
        runs=args.runs,
        warmup=args.warmup,
        timeout_s=args.timeout,
        prepare=args.prepare,
        stdin_bytes=stdin_bytes,
        ignore_failure=args.ignore_failure,
        ops=args.ops,
        metric_regex=args.metric_regex,
        track_size=args.track_size,
        auto=args.auto,
        max_runs=args.max_runs,
        target_ci_pct=args.target_ci,
    )


def _use_json(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "as_json", False) or getattr(args, "format", "terminal") == "json")


def _write_output_file(path_str: str, content: str, kind: str) -> None:
    target = Path(path_str)
    if target.exists() and target.is_dir():
        raise ValueError(f"Cannot write {kind} to directory: {path_str}")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"Failed to write {kind} to '{path_str}': {exc}") from exc


def _emit_exports(
    args: argparse.Namespace,
    samples_map: dict[str, list[float]],
    badge_info: tuple[str, float, str] | None = None,
) -> None:
    if getattr(args, "export_csv", None):
        _write_output_file(args.export_csv, export_csv(samples_map), "CSV")
    if getattr(args, "badge", None) and badge_info is not None:
        label, delta_pct, verdict = badge_info
        _write_output_file(args.badge, render_svg_badge(label, delta_pct, verdict), "SVG badge")


def _parse_diff_cmd(raw: str, idx: int) -> tuple[str, str]:
    stripped = raw.strip()
    if "=" in stripped:
        prefix, rest = stripped.split("=", 1)
        prefix_s = prefix.strip()
        rest_s = rest.strip()
        if (
            rest_s
            and _DIFF_LABEL_RE.match(prefix_s)
            and not _ENV_VAR_RE.match(prefix_s)
        ):
            return prefix_s, rest_s
    return f"cmd{idx + 1}", raw


def _handle_run(args: argparse.Namespace) -> int:
    opts = _options_from_args(args)
    if args.param:
        if args.save_baseline or args.history or args.badge:
            raise ValueError(
                "--save-baseline, --history, and --badge are not supported with --param sweeps."
            )
        if "=" not in args.param:
            raise ValueError("--param must look like name=v1,v2,v3")
        key, raw_vals = args.param.split("=", 1)
        key = key.strip()
        if not key:
            raise ValueError("--param key must not be empty.")
        placeholder = "{" + key + "}"
        if placeholder not in args.cmd:
            raise ValueError(f"--param placeholder '{placeholder}' not found in --cmd.")
        vals = [v.strip() for v in raw_vals.split(",") if v.strip()]
        if len(vals) < 2:
            raise ValueError("--param needs at least 2 comma-separated values.")
        for val in vals:
            if _PARAM_FORBIDDEN_RE.search(val):
                raise ValueError(
                    f"Unsafe shell metacharacter in --param value '{val}'."
                )

        sweep_entries: list[dict[str, Any]] = []
        numeric_points: list[tuple[float, float]] = []
        non_numeric: list[str] = []
        samples_map: dict[str, list[float]] = {}
        for val in vals:
            cmd = args.cmd.replace(placeholder, val)
            res = run_benchmark(f"{args.label}[{key}={val}]", cmd, opts).to_dict()
            sweep_entries.append({"param_value": val, **res})
            samples_map[f"{key}={val}"] = res["samples_ms"]
            try:
                num = float(val)
                if math.isfinite(num):
                    numeric_points.append((num, float(res["stats"]["mean_ms"])))
                else:
                    non_numeric.append(val)
            except ValueError:
                non_numeric.append(val)
        if non_numeric:
            print(
                f"benchy warning: non-numeric --param values ({', '.join(non_numeric)}) excluded from complexity fit.",
                file=sys.stderr,
            )
        complexity, r2 = estimate_complexity(numeric_points)
        payload = {
            "mode": "sweep",
            "param": key,
            "entries": sweep_entries,
            "complexity": complexity,
            "r_squared": r2,
        }
        _emit_exports(args, samples_map)
        if _use_json(args):
            print(json.dumps(payload, indent=2))
        else:
            print(f"benchy sweep ({key}): estimated {complexity} (R^2={r2:.4f})")
            for e in sweep_entries:
                print(
                    f"  {key}={e['param_value']}: mean={e['stats']['mean_ms']:.3f}ms  "
                    f"p50={e['stats']['p50_ms']:.3f}ms  p95={e['stats']['p95_ms']:.3f}ms"
                )
        return 0

    res = run_benchmark(args.label, args.cmd, opts).to_dict()
    res["mode"] = "run"
    res["git_sha"] = get_current_sha(".")
    if args.save_baseline:
        _write_output_file(args.save_baseline, json.dumps(res, indent=2), "baseline JSON")
    trend: list[float] | None = None
    if args.history:
        trend = append_history(
            Path(args.history),
            {"label": args.label, "mean_ms": res["stats"]["mean_ms"], "p50_ms": res["stats"]["p50_ms"]},
        )
        res["history_trend_ms"] = trend
    badge_verdict = "FAIL" if res.get("failed_runs", 0) > 0 else "PASS"
    _emit_exports(args, {args.label: res["samples_ms"]}, (args.label, 0.0, badge_verdict))
    if _use_json(args):
        print(json.dumps(res, indent=2))
    elif args.format == "markdown":
        print(format_run_markdown(res, collapsible=False))
    elif args.format == "pr":
        print(format_run_markdown(res, collapsible=True))
    else:
        print(format_run_terminal(res, trend))
    return 0


def _handle_compare(args: argparse.Namespace) -> int:
    opts = _options_from_args(args)
    payload = compare_git_refs(
        args.repo,
        args.ref_a,
        args.ref_b,
        args.cmd,
        opts,
        setup_cmd=args.setup,
        threshold_pct=args.threshold,
        alpha=args.alpha,
        expect_faster_pct=args.expect_faster,
        max_mem_increase_pct=args.max_mem_increase,
        max_size_increase_pct=args.max_size_increase,
    )
    cmp = payload["comparison"]
    csv_a = f"{args.ref_a} (baseline)" if args.ref_a == args.ref_b else args.ref_a
    csv_b = f"{args.ref_b} (candidate)" if args.ref_a == args.ref_b else args.ref_b
    _emit_exports(
        args,
        {
            csv_a: payload["baseline"]["samples_ms"],
            csv_b: payload["candidate"]["samples_ms"],
        },
        (f"{args.ref_a}..{args.ref_b}", cmp["delta_pct"], cmp["verdict"]),
    )
    if _use_json(args):
        print(json.dumps(payload, indent=2))
    elif args.format == "markdown":
        print(format_compare_markdown(payload, collapsible=False))
    elif args.format == "pr":
        print(format_compare_markdown(payload, collapsible=True))
    else:
        print(format_compare_terminal(payload))
    return 1 if cmp["verdict"] in ("REGRESSION", "FAILED_EXPECTATION") else 0


def _handle_diff(args: argparse.Namespace) -> int:
    if len(args.cmd) < 2:
        raise ValueError("`benchy diff` requires at least two --cmd flags.")
    opts = _options_from_args(args)
    entries: list[tuple[str, str, RunOptions]] = []
    for idx, raw in enumerate(args.cmd):
        label, cmd = _parse_diff_cmd(raw, idx)
        entries.append((label, cmd, opts))

    results, order = run_interleaved(
        entries,
        runs=opts.runs,
        warmup=opts.warmup,
        auto=opts.auto,
        max_runs=opts.max_runs,
        target_ci_pct=opts.target_ci_pct,
    )
    res_dicts = [r.to_dict() for r in results]
    pairwise: list[dict[str, Any]] = []
    for idx in range(1, len(results)):
        c_dict = compare_samples(
            results[0].samples_ms,
            results[idx].samples_ms,
            threshold_pct=args.threshold,
            alpha=args.alpha,
            expect_faster_pct=args.expect_faster,
            baseline_mem_kb=results[0].peak_rss_kb,
            candidate_mem_kb=results[idx].peak_rss_kb,
            max_mem_increase_pct=args.max_mem_increase,
            baseline_size_bytes=results[0].tracked_size_bytes,
            candidate_size_bytes=results[idx].tracked_size_bytes,
            max_size_increase_pct=args.max_size_increase,
        ).to_dict()
        pairwise.append({"baseline": res_dicts[0]["label"], "candidate": res_dicts[idx]["label"], **c_dict})

    comparison = compare_samples(
        results[0].samples_ms,
        results[1].samples_ms,
        threshold_pct=args.threshold,
        alpha=args.alpha,
        expect_faster_pct=args.expect_faster,
        baseline_mem_kb=results[0].peak_rss_kb,
        candidate_mem_kb=results[1].peak_rss_kb,
        max_mem_increase_pct=args.max_mem_increase,
        baseline_size_bytes=results[0].tracked_size_bytes,
        candidate_size_bytes=results[1].tracked_size_bytes,
        max_size_increase_pct=args.max_size_increase,
    ).to_dict()

    payload: dict[str, Any] = {
        "mode": "diff",
        "entries": res_dicts,
        "comparison": comparison,
        "comparisons": pairwise,
        "interleaved_samples": len(order),
    }

    csv_map: dict[str, list[float]] = {}
    for idx, r in enumerate(res_dicts):
        lbl = r["label"]
        if lbl in csv_map:
            lbl = f"{lbl} ({idx + 1})"
        csv_map[lbl] = r["samples_ms"]

    any_failed = any(p["verdict"] in ("REGRESSION", "FAILED_EXPECTATION") for p in pairwise)
    badge_cmp = next((p for p in pairwise if p["verdict"] in ("REGRESSION", "FAILED_EXPECTATION")), comparison)
    _emit_exports(
        args,
        csv_map,
        (f"{res_dicts[0]['label']} vs {res_dicts[1]['label']}", badge_cmp["delta_pct"], badge_cmp["verdict"]),
    )
    if _use_json(args):
        print(json.dumps(payload, indent=2))
    elif args.format == "markdown":
        print(format_diff_markdown(payload, collapsible=False))
    elif args.format == "pr":
        print(format_diff_markdown(payload, collapsible=True))
    else:
        print(format_diff_terminal(payload))
    return 1 if any_failed else 0


def _handle_check(args: argparse.Namespace) -> int:
    baseline_path = Path(args.baseline)
    if not baseline_path.is_file():
        raise ValueError(f"Baseline file not found: {args.baseline}")
    try:
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        if not isinstance(baseline, dict) or not isinstance(baseline.get("samples_ms"), list):
            raise ValueError("baseline JSON must contain a 'samples_ms' list")
        raw_samples = baseline["samples_ms"]
        if len(raw_samples) < 1:
            raise ValueError("baseline 'samples_ms' must contain at least 1 sample")
        base_samples: list[float] = []
        for x in raw_samples:
            if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(float(x)):
                raise ValueError(f"invalid sample value in baseline: {x!r}")
            base_samples.append(float(x))
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise ValueError(f"Invalid baseline JSON in {args.baseline}: {exc}") from exc

    opts = _options_from_args(args)
    cand = run_benchmark(args.label, args.cmd, opts).to_dict()
    cmp = compare_samples(
        base_samples,
        cand["samples_ms"],
        threshold_pct=args.threshold,
        alpha=args.alpha,
        expect_faster_pct=args.expect_faster,
        baseline_mem_kb=baseline.get("peak_rss_kb"),
        candidate_mem_kb=cand.get("peak_rss_kb"),
        max_mem_increase_pct=args.max_mem_increase,
        baseline_size_bytes=baseline.get("tracked_size_bytes"),
        candidate_size_bytes=cand.get("tracked_size_bytes"),
        max_size_increase_pct=args.max_size_increase,
    ).to_dict()
    payload = {"mode": "check", "baseline": baseline, "candidate": cand, "comparison": cmp}
    base_lbl = str(baseline.get("label", "baseline"))
    cand_lbl = args.label if args.label != base_lbl else f"{args.label} (candidate)"
    _emit_exports(
        args,
        {base_lbl: base_samples, cand_lbl: cand["samples_ms"]},
        (args.label, cmp["delta_pct"], cmp["verdict"]),
    )
    if _use_json(args):
        print(json.dumps(payload, indent=2))
    elif args.format == "markdown":
        print(format_compare_markdown(payload, collapsible=False))
    elif args.format == "pr":
        print(format_compare_markdown(payload, collapsible=True))
    else:
        print(format_compare_terminal(payload))
    return 1 if cmp["verdict"] in ("REGRESSION", "FAILED_EXPECTATION") else 0


def _handle_bisect(args: argparse.Namespace) -> int:
    opts = _options_from_args(args)
    payload = bisect_performance(
        args.repo,
        args.good_ref,
        args.bad_ref,
        args.cmd,
        opts,
        setup_cmd=args.setup,
        threshold_pct=args.threshold,
        alpha=args.alpha,
        max_mem_increase_pct=args.max_mem_increase,
        max_size_increase_pct=args.max_size_increase,
    )
    if _use_json(args):
        print(json.dumps(payload, indent=2))
    else:
        print(
            f"benchy bisect: first regressed commit is {payload['first_bad_short']} "
            f"({payload['first_bad_subject']})"
        )
        print(
            f"  Delta: {payload['comparison']['delta_pct']:+.2f}%  "
            f"(Welch p={payload['comparison']['welch_p']:.6f}, steps={len(payload['steps'])})"
        )
    return 0


def _handle_suite(args: argparse.Namespace) -> int:
    cfg_path = Path(args.config or args.config_pos or "benchy.json")
    if not cfg_path.is_file():
        raise ValueError(f"Suite config not found: {args.config}")
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(cfg, dict) or not isinstance(cfg.get("benchmarks"), list):
            raise ValueError("'benchmarks' must be a JSON array")
        benchmarks = cfg["benchmarks"]
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise ValueError(f"Invalid suite config {args.config}: {exc}") from exc

    suite_results: list[dict[str, Any]] = []
    samples_map: dict[str, list[float]] = {}
    any_fail = False
    for idx, item in enumerate(benchmarks):
        if not isinstance(item, dict):
            raise ValueError(f"Suite benchmark entry #{idx} must be a JSON object.")
        name = item.get("name")
        cmd = item.get("cmd")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"Suite benchmark entry #{idx} missing non-empty string 'name'.")
        if not isinstance(cmd, str) or not cmd.strip():
            raise ValueError(f"Suite benchmark entry '{name}' missing non-empty string 'cmd'.")

        stdin_bytes: bytes | None = None
        if item.get("stdin") is not None:
            sp = Path(str(item["stdin"]))
            if not sp.is_file():
                raise ValueError(f"Suite stdin file not found for '{name}': {sp}")
            stdin_bytes = sp.read_bytes()

        runs = int(item.get("runs", 8))
        warmup = int(item.get("warmup", 2))
        timeout_val = float(item["timeout"]) if item.get("timeout") is not None else None
        max_runs = int(item.get("max_runs", 40))
        target_ci = float(item.get("target_ci", 3.0))
        if runs < 1 or warmup < 0:
            raise ValueError(f"Suite entry '{name}' has invalid runs/warmup.")
        if timeout_val is not None and (not math.isfinite(timeout_val) or timeout_val <= 0.0):
            raise ValueError(f"Suite entry '{name}' has invalid timeout.")

        opts = RunOptions(
            runs=runs,
            warmup=warmup,
            timeout_s=timeout_val,
            prepare=item.get("prepare"),
            stdin_bytes=stdin_bytes,
            ignore_failure=bool(item.get("ignore_failure", False)),
            ops=int(item["ops"]) if item.get("ops") is not None else None,
            metric_regex=item.get("metric_regex"),
            track_size=item.get("track_size"),
            auto=bool(item.get("auto", False)),
            max_runs=max_runs,
            target_ci_pct=target_ci,
        )
        res = run_benchmark(name, cmd, opts).to_dict()
        samples_map[name] = res["samples_ms"]
        max_mean_ms = item.get("max_mean_ms")
        verdict = "PASS"
        if max_mean_ms is not None and res["stats"]["mean_ms"] > float(max_mean_ms):
            verdict = "REGRESSION"
            any_fail = True
        suite_results.append({"name": name, "verdict": verdict, "max_mean_ms": max_mean_ms, "result": res})

    payload = {"mode": "suite", "passed": not any_fail, "benchmarks": suite_results}
    _emit_exports(args, samples_map)
    if _use_json(args):
        print(json.dumps(payload, indent=2))
    elif args.format in ("markdown", "pr"):
        rows = [
            "| Benchmark | Verdict | Mean (ms) | p95 (ms) | Max Mean (ms) |",
            "| :--- | :---: | ---: | ---: | ---: |",
        ]
        for row in suite_results:
            st = row["result"]["stats"]
            cap = f"{float(row['max_mean_ms']):.3f}" if row["max_mean_ms"] is not None else "-"
            rows.append(f"| `{row['name']}` | `{row['verdict']}` | {st['mean_ms']:.3f} | {st['p95_ms']:.3f} | {cap} |")
        table = "\n".join(rows)
        header = f"**benchy suite: `{'PASS' if not any_fail else 'FAIL'}`**"
        if args.format == "pr":
            print(f"<details>\n<summary>{header}</summary>\n\n{table}\n</details>")
        else:
            print(f"{header}\n\n{table}")
    else:
        for row in suite_results:
            st = row["result"]["stats"]
            print(f"  [{row['verdict']}] {row['name']}: mean={st['mean_ms']:.3f}ms  p95={st['p95_ms']:.3f}ms")
    return 1 if any_fail else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    try:
        if args.subcommand == "run":
            return _handle_run(args)
        if args.subcommand == "compare":
            return _handle_compare(args)
        if args.subcommand == "diff":
            return _handle_diff(args)
        if args.subcommand == "check":
            return _handle_check(args)
        if args.subcommand == "bisect":
            return _handle_bisect(args)
        if args.subcommand == "suite":
            return _handle_suite(args)
        if args.subcommand == "doctor":
            payload = run_doctor()
            if args.as_json:
                print(json.dumps(payload, indent=2))
            else:
                print(format_doctor_terminal(payload))
            if args.strict and payload["readiness"] == "UNSTABLE":
                return 1
            return 0
        if args.subcommand == "demo":
            payload = run_demo(runs=args.runs, warmup=args.warmup)
            if args.as_json:
                print(json.dumps(payload, indent=2))
            else:
                print(format_compare_terminal(payload))
            return 0
        return 2
    except (ValueError, GitOperationError) as exc:
        print(f"benchy error: {exc}", file=sys.stderr)
        return 2
    except BenchmarkCommandError as exc:
        print(f"benchy benchmark failure: {exc}", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        print("benchy interrupted.", file=sys.stderr)
        return 130
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 143
