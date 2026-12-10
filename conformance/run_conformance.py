#!/usr/bin/env python3
"""Cross-language conformance suite for benchy (Python, Node.js, Rust).

Verifies identical CLI contracts, exit codes, JSON schemas, exports, git worktree
isolation, bisect, check, diff, suite, param sweeps, doctor, and demo across all
three zero-dependency implementations.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

REQUIRED_STATS_KEYS = {
    "count",
    "min_ms",
    "max_ms",
    "mean_ms",
    "stddev_ms",
    "p50_ms",
    "p95_ms",
    "p99_ms",
    "mad_ms",
    "cv_pct",
    "outlier_indices",
    "bimodal",
    "noisy",
}

REQUIRED_RESULT_KEYS = {
    "label",
    "command",
    "stats",
    "samples_ms",
    "user_mean_ms",
    "sys_mean_ms",
    "peak_rss_kb",
    "ops_per_sec",
    "ns_per_op",
    "custom_metric_stats",
    "tracked_size_bytes",
    "failed_runs",
    "environment",
}

REQUIRED_COMPARISON_KEYS = {
    "baseline_mean_ms",
    "candidate_mean_ms",
    "baseline_p50_ms",
    "candidate_p50_ms",
    "delta_pct",
    "p50_delta_pct",
    "speedup",
    "welch_t",
    "welch_p",
    "mann_whitney_u",
    "mann_whitney_p",
    "effect_size_d",
    "significant",
    "verdict",
    "reason",
    "mem_delta_pct",
    "size_delta_pct",
}


def discover_runtimes(require_all: bool) -> dict[str, tuple[list[str], dict[str, str]]]:
    runtimes: dict[str, tuple[list[str], dict[str, str]]] = {}

    py_env = os.environ.copy()
    py_env["PYTHONPATH"] = str(ROOT / "python")
    runtimes["python"] = ([sys.executable, "-m", "benchy"], py_env)

    node_bin = ROOT / "node" / "bin" / "benchy.js"
    if node_bin.is_file():
        runtimes["node"] = (["node", str(node_bin)], os.environ.copy())
    elif require_all:
        raise RuntimeError(f"Missing Node CLI at {node_bin}")

    exe_name = "benchy.exe" if os.name == "nt" else "benchy"
    rust_bin = ROOT / "rust" / "target" / "debug" / exe_name
    if not rust_bin.is_file():
        rust_bin = ROOT / "rust" / "target" / "release" / exe_name
    if rust_bin.is_file():
        runtimes["rust"] = ([str(rust_bin)], os.environ.copy())
    elif require_all:
        raise RuntimeError(
            "Missing compiled Rust binary (run `cargo build` in rust/). "
            "Pass without --require-all to skip Rust."
        )

    if require_all and set(runtimes.keys()) != {"python", "node", "rust"}:
        raise RuntimeError(f"Expected python, node, rust; got {sorted(runtimes.keys())}")
    return runtimes


def run_cmd(
    base: list[str],
    args: list[str],
    env: dict[str, str],
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        base + args,
        capture_output=True,
        text=True,
        env=env,
        cwd=str(cwd) if cwd else None,
        timeout=120,
    )


def git(args: list[str], cwd: Path) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def make_test_repo(repo: Path) -> list[str]:
    repo.mkdir(parents=True, exist_ok=True)
    git(["init"], repo)
    git(["checkout", "-B", "main"], repo)
    git(["config", "user.email", "test@benchy.dev"], repo)
    git(["config", "user.name", "benchy test"], repo)
    git(["config", "commit.gpgsign", "false"], repo)

    shas: list[str] = []
    delays = [
        ("0.002", "commit 0: fast baseline"),
        ("0.002", "commit 1: still fast"),
        ("0.080", "commit 2: introduces slowdown"),
        ("0.080", "commit 3: stays slow"),
    ]
    script = repo / "work.py"
    for delay, msg in delays:
        script.write_text(f"# {msg}\nimport time; time.sleep({delay})\n", encoding="utf-8")
        git(["add", "work.py"], repo)
        git(["commit", "--no-gpg-sign", "-m", msg], repo)
        shas.append(git(["rev-parse", "HEAD"], repo))
    return shas


def verify_stats_schema(name: str, stats: dict) -> None:
    missing = REQUIRED_STATS_KEYS - set(stats.keys())
    assert not missing, f"[{name}] stats missing keys: {missing}"


def verify_result_schema(name: str, res: dict) -> None:
    missing = REQUIRED_RESULT_KEYS - set(res.keys())
    assert not missing, f"[{name}] result missing keys: {missing}"
    verify_stats_schema(name, res["stats"])
    env = res["environment"]
    assert env["os"] in {"linux", "macos", "windows"}, f"[{name}] bad os: {env['os']}"
    assert env["arch"] in {"x86_64", "aarch64"} or isinstance(env["arch"], str)
    assert isinstance(env["cpu_count"], int) and env["cpu_count"] >= 1


def verify_comparison_schema(name: str, cmp: dict) -> None:
    missing = REQUIRED_COMPARISON_KEYS - set(cmp.keys())
    assert not missing, f"[{name}] comparison missing keys: {missing}"


def verify_runtime(name: str, base: list[str], env: dict[str, str]) -> None:
    print(f"==> Conformance: {name}")
    py = sys.executable

    # 1. Version, help, subcommand help, unknown subcommand/flag, invalid numeric args
    p = run_cmd(base, ["--version"], env)
    assert p.returncode == 0 and "1.0.0" in p.stdout, f"[{name}] --version failed: {p.stdout} {p.stderr}"

    p = run_cmd(base, ["--help"], env)
    assert p.returncode == 0, f"[{name}] --help failed"

    p = run_cmd(base, ["run", "--help"], env)
    assert p.returncode == 0, f"[{name}] run --help failed"

    p = run_cmd(base, ["nonexistent-subcommand"], env)
    assert p.returncode == 2, f"[{name}] unknown subcommand expected 2, got {p.returncode}"

    p = run_cmd(base, ["run", "--cmd", f'"{py}" -c "pass"', "--unknown-xyz"], env)
    assert p.returncode == 2, f"[{name}] unknown flag expected 2, got {p.returncode}"

    p = run_cmd(base, ["run", "--cmd", f'"{py}" -c "pass"', "--runs", "0"], env)
    assert p.returncode == 2, f"[{name}] --runs 0 expected 2, got {p.returncode}"

    p = run_cmd(base, ["run", "--cmd", f'"{py}" -c "pass"', "--timeout", "-1"], env)
    assert p.returncode == 2, f"[{name}] --timeout -1 expected 2, got {p.returncode}"

    p = run_cmd(base, ["run", "--cmd", f'"{py}" -c "pass"', "--format", "xml"], env)
    assert p.returncode == 2, f"[{name}] --format xml expected 2, got {p.returncode}"

    # 2. doctor --json
    p = run_cmd(base, ["doctor", "--json"], env)
    assert p.returncode == 0, f"[{name}] doctor failed: {p.stderr}"
    doc = json.loads(p.stdout)
    assert doc["mode"] == "doctor"
    assert doc["readiness"] in {"READY", "NOISY", "UNSTABLE"}
    assert doc["os"] in {"linux", "macos", "windows"}
    assert isinstance(doc["checks"], list) and len(doc["checks"]) >= 2

    with tempfile.TemporaryDirectory(prefix=f"benchy-conf-{name}-") as td:
        tmp = Path(td)
        tracked = tmp / "artifact.bin"
        tracked.write_bytes(b"x" * 256)
        csv_file = tmp / "out.csv"
        svg_file = tmp / "badge.svg"
        base_file = tmp / "baseline.json"
        hist_file = tmp / "history.jsonl"

        # 3. run with ops, metric-regex, track-size, csv, badge, baseline, history
        run_args = [
            "run",
            "--cmd",
            f'"{py}" -c "print(\'score=42.5\')"',
            "--runs",
            "4",
            "--warmup",
            "1",
            "--label",
            "=evil<tag>",
            "--ops",
            "1000",
            "--metric-regex",
            "score=([0-9.]+)",
            "--track-size",
            str(tracked),
            "--export-csv",
            str(csv_file),
            "--badge",
            str(svg_file),
            "--save-baseline",
            str(base_file),
            "--history",
            str(hist_file),
            "--json",
        ]
        p = run_cmd(base, run_args, env)
        assert p.returncode == 0, f"[{name}] run failed: {p.stderr}"
        run_data = json.loads(p.stdout)
        assert run_data["mode"] == "run"
        assert "git_sha" in run_data
        verify_result_schema(name, run_data)
        assert run_data["stats"]["count"] == 4
        assert run_data["ops_per_sec"] is not None and run_data["ns_per_op"] is not None
        assert run_data["tracked_size_bytes"] == 256
        assert run_data["custom_metric_stats"] is not None
        assert abs(run_data["custom_metric_stats"]["mean_ms"] - 42.5) < 1e-4

        # Verify CSV formula sanitization & SVG XML escaping & history JSONL
        csv_text = csv_file.read_text("utf-8")
        assert "'=evil<tag>" in csv_text, f"[{name}] CSV not sanitized: {csv_text}"
        svg_text = svg_file.read_text("utf-8")
        assert "&lt;tag&gt;" in svg_text and "<tag>" not in svg_text, f"[{name}] SVG not escaped: {svg_text}"
        hist_lines = [ln for ln in hist_file.read_text("utf-8").splitlines() if ln.strip()]
        assert len(hist_lines) == 1 and json.loads(hist_lines[0])["label"] == "=evil<tag>"

        # 4. check against saved baseline
        p = run_cmd(
            base,
            [
                "check",
                "--baseline",
                str(base_file),
                "--cmd",
                f'"{py}" -c "pass"',
                "--runs",
                "4",
                "--warmup",
                "1",
                "--threshold",
                "500",
                "--json",
            ],
            env,
        )
        assert p.returncode == 0, f"[{name}] check failed: {p.stderr}"
        chk = json.loads(p.stdout)
        assert chk["mode"] == "check"
        verify_comparison_schema(name, chk["comparison"])

        # 5. param sweep + validation
        p = run_cmd(
            base,
            [
                "run",
                "--cmd",
                f'"{py}" -c "x = {{n}}"',
                "--param",
                "n=10,20,40",
                "--runs",
                "2",
                "--warmup",
                "0",
                "--json",
            ],
            env,
        )
        assert p.returncode == 0, f"[{name}] param sweep failed: {p.stderr}"
        sweep = json.loads(p.stdout)
        assert sweep["mode"] == "sweep" and sweep["param"] == "n"
        assert len(sweep["entries"]) == 3
        assert sweep["entries"][0]["param_value"] == "10"

        # Missing placeholder rejected
        p = run_cmd(base, ["run", "--cmd", f'"{py}" -c "pass"', "--param", "n=1,2,3"], env)
        assert p.returncode == 2, f"[{name}] missing {{n}} expected 2, got {p.returncode}"

        # Shell metacharacters rejected
        p = run_cmd(base, ["run", "--cmd", f'"{py}" -c "x={{n}}"', "--param", "n=1,2;echo"], env)
        assert p.returncode == 2, f"[{name}] shell metachars expected 2, got {p.returncode}"

        # 6. diff with 3 labeled commands + env-var command non-split
        p = run_cmd(
            base,
            [
                "diff",
                "--cmd",
                f'a="{py}" -c "pass"',
                "--cmd",
                f'b="{py}" -c "pass"',
                "--cmd",
                f'c="{py}" -c "pass"',
                "--runs",
                "3",
                "--warmup",
                "1",
                "--threshold",
                "500",
                "--json",
            ],
            env,
        )
        assert p.returncode == 0, f"[{name}] diff failed: {p.stderr}"
        diff_data = json.loads(p.stdout)
        assert diff_data["mode"] == "diff"
        assert [e["label"] for e in diff_data["entries"]] == ["a", "b", "c"]
        assert "comparisons" in diff_data and len(diff_data["comparisons"]) == 2
        verify_comparison_schema(name, diff_data["comparison"])

        # 7. compare & bisect on real temp git repo
        repo = tmp / "repo"
        shas = make_test_repo(repo)
        # Add uncommitted dirty file to ensure worktree isolation preserves it
        dirty = repo / "dirty.txt"
        dirty.write_text("keep-me\n", encoding="utf-8")

        p = run_cmd(
            base,
            [
                "compare",
                shas[0],
                shas[2],
                "--repo",
                str(repo),
                "--cmd",
                f'"{py}" work.py',
                "--runs",
                "6",
                "--warmup",
                "1",
                "--threshold",
                "30",
                "--json",
            ],
            env,
        )
        assert p.returncode == 1, f"[{name}] compare regression expected exit 1, got {p.returncode} ({p.stderr})"
        cmp_data = json.loads(p.stdout)
        assert cmp_data["mode"] == "compare"
        assert cmp_data["comparison"]["verdict"] == "REGRESSION"
        verify_comparison_schema(name, cmp_data["comparison"])
        assert dirty.read_text("utf-8") == "keep-me\n", f"[{name}] dirty file modified!"

        # Check worktrees were cleaned up
        wt_list = git(["worktree", "list"], repo)
        assert len(wt_list.splitlines()) == 1, f"[{name}] leaked worktrees: {wt_list}"

        # Bisect
        p = run_cmd(
            base,
            [
                "bisect",
                shas[0],
                shas[3],
                "--repo",
                str(repo),
                "--cmd",
                f'"{py}" work.py',
                "--runs",
                "6",
                "--warmup",
                "1",
                "--threshold",
                "30",
                "--json",
            ],
            env,
        )
        assert p.returncode == 0, f"[{name}] bisect failed: {p.stderr}"
        bi = json.loads(p.stdout)
        assert bi["mode"] == "bisect"
        assert bi["first_bad_commit"] == shas[2], f"[{name}] wrong bisect culprit: {bi}"
        assert isinstance(bi["steps"], list) and len(bi["steps"]) >= 1

        # Reversed non-ancestor bisect must fail with exit 2
        p = run_cmd(
            base,
            ["bisect", shas[3], shas[0], "--repo", str(repo), "--cmd", f'"{py}" work.py', "--runs", "2"],
            env,
        )
        assert p.returncode == 2, f"[{name}] non-ancestor bisect expected 2, got {p.returncode}"

        # 8. suite
        suite_cfg = tmp / "benchy.json"
        suite_cfg.write_text(
            json.dumps(
                {
                    "defaults": {"runs": 3, "warmup": 0},
                    "benchmarks": [
                        {"name": "noop", "cmd": f'"{py}" -c "pass"'},
                        {"name": "fast_budget", "cmd": f'"{py}" -c "pass"', "max_mean_ms": 5000.0},
                    ],
                }
            ),
            encoding="utf-8",
        )
        p = run_cmd(base, ["suite", str(suite_cfg), "--json"], env)
        assert p.returncode == 0, f"[{name}] suite failed: {p.stderr}"
        su = json.loads(p.stdout)
        assert su["mode"] == "suite" and su["passed"] is True and len(su["benchmarks"]) == 2

        # 9. demo
        p = run_cmd(base, ["demo", "--runs", "8", "--warmup", "1", "--json"], env)
        assert p.returncode == 0, f"[{name}] demo expected exit 0, got {p.returncode}: {p.stderr}"
        dm = json.loads(p.stdout)
        assert dm["mode"] == "demo" and dm["comparison"]["verdict"] == "REGRESSION", dm
        verify_comparison_schema(name, dm["comparison"])

        # 10. Large output (>128KB) must not deadlock pipes & timeout must enforce
        p = run_cmd(
            base,
            [
                "run",
                "--cmd",
                f'"{py}" -c "import sys; sys.stdout.write(\'a\'*200000); sys.stderr.write(\'b\'*200000)"',
                "--runs",
                "2",
                "--warmup",
                "0",
                "--json",
            ],
            env,
        )
        assert p.returncode == 0, f"[{name}] large output deadlocked/failed: {p.stderr}"

        p = run_cmd(
            base,
            [
                "run",
                "--cmd",
                f'"{py}" -c "import time; time.sleep(5)"',
                "--runs",
                "1",
                "--warmup",
                "0",
                "--timeout",
                "0.2",
            ],
            env,
        )
        assert p.returncode == 1, f"[{name}] timeout expected exit 1, got {p.returncode}"

    print(f"  PASS: {name}")


def main() -> int:
    parser = argparse.ArgumentParser(description="benchy cross-language conformance suite")
    parser.add_argument(
        "--require-all",
        action="store_true",
        help="Fail if any of Python, Node.js, or Rust runtimes are unavailable.",
    )
    args = parser.parse_args()
    runtimes = discover_runtimes(require_all=args.require_all)
    for name, (base, env) in runtimes.items():
        verify_runtime(name, base, env)
    print(f"\nAll {len(runtimes)} runtimes passed full cross-language conformance!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
