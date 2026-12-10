"""CLI contract, report formats, baseline/suite, and zero-dependency tests."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import tomllib
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from benchy.cli import main
from benchy.reporter import (
    append_history,
    format_compare_markdown,
    format_compare_terminal,
    format_diff_markdown,
    format_diff_terminal,
    format_doctor_terminal,
    format_run_markdown,
    format_run_terminal,
    render_svg_badge,
    sparkline,
)


class TestCliAndReports(unittest.TestCase):
    def _run_cli(self, argv: list[str]) -> tuple[int, str]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(argv)
        return code, buf.getvalue()

    def test_zero_dependencies_across_all_three_manifests(self) -> None:
        root = Path(__file__).resolve().parents[2]
        py_cfg = tomllib.loads((root / "python" / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(py_cfg["project"]["dependencies"], [])

        node_cfg = json.loads((root / "node" / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(node_cfg.get("dependencies", {}), {})

        cargo = tomllib.loads((root / "rust" / "Cargo.toml").read_text(encoding="utf-8"))
        self.assertEqual(cargo.get("dependencies", {}), {})

    def test_run_baseline_check_csv_badge_and_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            base_json = tmp_path / "baseline.json"
            csv_path = tmp_path / "samples.csv"
            svg_path = tmp_path / "badge.svg"
            hist_path = tmp_path / "history.jsonl"

            fast_cmd = f'"{sys.executable}" -c "import time; time.sleep(0.002)"'
            code, out = self._run_cli(
                [
                    "run",
                    "--cmd",
                    fast_cmd,
                    "--runs",
                    "8",
                    "--warmup",
                    "1",
                    "--save-baseline",
                    str(base_json),
                    "--export-csv",
                    str(csv_path),
                    "--badge",
                    str(svg_path),
                    "--history",
                    str(hist_path),
                    "--json",
                ]
            )
            self.assertEqual(code, 0)
            data = json.loads(out)
            self.assertEqual(data["mode"], "run")
            self.assertTrue(base_json.is_file())
            self.assertIn("label,run_index,wall_ms", csv_path.read_text(encoding="utf-8"))
            self.assertIn("<svg", svg_path.read_text(encoding="utf-8"))
            self.assertTrue(hist_path.is_file())

            # Check against regressed command -> exit 1 + PR collapsible markdown
            slow_cmd = f'"{sys.executable}" -c "import time; time.sleep(0.15)"'
            code2, pr_out = self._run_cli(
                [
                    "check",
                    "--baseline",
                    str(base_json),
                    "--cmd",
                    slow_cmd,
                    "--runs",
                    "8",
                    "--warmup",
                    "1",
                    "--format",
                    "pr",
                ]
            )
            self.assertEqual(code2, 1)
            self.assertIn("<details>", pr_out)
            self.assertIn("REGRESSION", pr_out)

    def test_corrupt_and_missing_baseline_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text("{not valid json", encoding="utf-8")
            code1, _ = self._run_cli(["check", "--baseline", str(bad), "--cmd", "true"])
            self.assertEqual(code1, 2)
            code2, _ = self._run_cli(["check", "--baseline", str(Path(tmp) / "nope.json"), "--cmd", "true"])
            self.assertEqual(code2, 2)

    def test_param_sweep_and_diff_and_suite(self) -> None:
        cmd = f'"{sys.executable}" -c "sum(range({{n}}))"'
        code, out = self._run_cli(
            ["run", "--cmd", cmd, "--param", "n=100,1000,10000", "--runs", "3", "--warmup", "1", "--json"]
        )
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["mode"], "sweep")
        self.assertEqual(len(data["entries"]), 3)

        code_d, out_d = self._run_cli(
            [
                "diff",
                "--cmd",
                f'a="{sys.executable}" -c "pass"',
                "--cmd",
                f'b="{sys.executable}" -c "pass"',
                "--runs",
                "3",
                "--warmup",
                "1",
                "--json",
            ]
        )
        self.assertEqual(code_d, 0)
        self.assertEqual(json.loads(out_d)["mode"], "diff")

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "benchy.json"
            cfg.write_text(
                json.dumps(
                    {
                        "benchmarks": [
                            {"name": "fast", "cmd": f'"{sys.executable}" -c "pass"', "runs": 3, "warmup": 0, "max_mean_ms": 5000},
                            {"name": "cap_fail", "cmd": f'"{sys.executable}" -c "import time; time.sleep(0.015)"', "runs": 2, "warmup": 0, "max_mean_ms": 1.0},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            code_s, out_s = self._run_cli(["suite", "--config", str(cfg), "--json"])
            self.assertEqual(code_s, 1)
            sdata = json.loads(out_s)
            self.assertFalse(sdata["passed"])

    def test_demo_doctor_and_sparkline(self) -> None:
        code_doc, out_doc = self._run_cli(["doctor", "--json"])
        self.assertEqual(code_doc, 0)
        self.assertEqual(json.loads(out_doc)["mode"], "doctor")

        code_demo, out_demo = self._run_cli(["demo", "--runs", "8", "--warmup", "1", "--json"])
        self.assertEqual(code_demo, 0)
        demo_data = json.loads(out_demo)
        self.assertEqual(demo_data["mode"], "demo")
        self.assertEqual(demo_data["comparison"]["verdict"], "REGRESSION")

        self.assertEqual(len(sparkline([1.0, 2.0, 3.0, 2.0, 5.0])), 5)
        self.assertEqual(sparkline([4.0, 4.0, 4.0]), "▄▄▄")


    def test_all_reporter_formatters_and_history_helpers(self) -> None:
        self.assertEqual(sparkline([]), "")
        for verdict in ("PASS", "IMPROVEMENT", "REGRESSION", "INCONCLUSIVE", "FAILED_EXPECTATION", "FAIL"):
            svg = render_svg_badge("bench", 1.25, verdict)
            self.assertIn("<svg", svg)

        run_res = {
            "label": "sample",
            "command": "echo hi",
            "stats": {
                "count": 5,
                "mean_ms": 12.345,
                "p50_ms": 12.0,
                "p95_ms": 15.0,
                "p99_ms": 16.0,
                "min_ms": 10.0,
                "max_ms": 16.0,
                "stddev_ms": 2.5,
                "mad_ms": 1.0,
                "cv_pct": 20.25,
                "bimodal": True,
                "noisy": True,
                "outlier_indices": [4],
            },
            "user_mean_ms": 5.0,
            "sys_mean_ms": 1.2,
            "peak_rss_kb": 10240.0,
            "ops_per_sec": 1000.0,
            "ns_per_op": 1_000_000.0,
            "custom_metric_stats": {"mean_ms": 3.5, "p50_ms": 3.5, "p95_ms": 3.6},
            "tracked_size_bytes": 4096,
            "failed_runs": 1,
        }
        term_run = format_run_terminal(run_res, trend=[10.0, 11.0, 12.3])
        self.assertIn("CPU", term_run)
        self.assertIn("Memory", term_run)
        self.assertIn("Speed", term_run)
        self.assertIn("Metric", term_run)
        self.assertIn("Size", term_run)
        self.assertIn("Trend", term_run)
        self.assertIn("Bimodal", term_run)
        self.assertIn("High variance", term_run)
        self.assertIn("Outliers", term_run)

        md_run = format_run_markdown(run_res, collapsible=False)
        pr_run = format_run_markdown(run_res, collapsible=True)
        self.assertIn("Peak RSS", md_run)
        self.assertIn("Tracked size", md_run)
        self.assertIn("<details>", pr_run)

        cmp_payload = {
            "mode": "compare",
            "baseline": {**run_res, "label": "base"},
            "candidate": {**run_res, "label": "cand"},
            "comparison": {
                "delta_pct": 12.0,
                "p50_delta_pct": 10.0,
                "speedup": 0.89,
                "welch_p": 0.001,
                "mann_whitney_p": 0.002,
                "effect_size_d": 1.8,
                "verdict": "REGRESSION",
                "reason": "Slowdown",
                "mem_delta_pct": 4.0,
                "size_delta_pct": 2.0,
            },
        }
        self.assertIn("failed runs", format_compare_terminal(cmp_payload))
        self.assertIn("Peak RSS delta", format_compare_markdown(cmp_payload, collapsible=False))

        diff_payload = {
            "entries": [
                {"label": "fast", "stats": {"mean_ms": 5.0, "p50_ms": 5.0, "p95_ms": 5.5}},
                {"label": "slow", "stats": {"mean_ms": 10.0, "p50_ms": 10.0, "p95_ms": 11.0}},
            ],
            "comparison": cmp_payload["comparison"],
        }
        self.assertIn("leaderboard", format_diff_terminal(diff_payload))
        self.assertIn("2.00x slower", format_diff_markdown(diff_payload, collapsible=False))
        self.assertIn("<details>", format_diff_markdown(diff_payload, collapsible=True))

        doc_payload = {
            "readiness": "GOOD",
            "os": "linux",
            "arch": "x86_64",
            "cpu_count": 4,
            "checks": [
                {"name": "ci", "status": "ok", "value": "no"},
                {"name": "load", "status": "warn", "value": "2.0", "advice": "Close apps"},
            ],
        }
        doc_term = format_doctor_terminal(doc_payload)
        self.assertIn("Close apps", doc_term)

        with tempfile.TemporaryDirectory() as tmp:
            hist = Path(tmp) / "history.jsonl"
            hist.write_text("not-json\n{}\n", encoding="utf-8")
            trend = append_history(hist, {"label": "a", "mean_ms": 5.5})
            self.assertEqual(trend, [5.5])

    def test_cli_output_formats_compare_bisect_and_suite_validation(self) -> None:
        py = sys.executable
        pass_cmd = f'"{py}" -c "pass"'

        # run formats: terminal, markdown, pr, plus sweep terminal with non-numeric value
        for fmt in ("terminal", "markdown", "pr"):
            code, out = self._run_cli(["run", "--cmd", pass_cmd, "--runs", "2", "--warmup", "0", "--format", fmt])
            self.assertEqual(code, 0)
            self.assertTrue(out.strip())

        code_sw, out_sw = self._run_cli(
            ["run", "--cmd", f'"{py}" -c "pass # {{n}}"' , "--param", "n=10,abc,20", "--runs", "2", "--warmup", "0"]
        )
        self.assertEqual(code_sw, 0)
        self.assertIn("benchy sweep", out_sw)

        # diff formats: terminal, markdown, pr
        for fmt in ("terminal", "markdown", "pr"):
            code, out = self._run_cli(
                [
                    "diff",
                    "--cmd",
                    f"a={pass_cmd}",
                    "--cmd",
                    f"b={pass_cmd}",
                    "--runs",
                    "2",
                    "--warmup",
                    "0",
                    "--threshold",
                    "500",
                    "--format",
                    fmt,
                ]
            )
            self.assertEqual(code, 0)
            self.assertTrue(out.strip())

        # doctor terminal + demo terminal + failing command exit code
        code_doc, out_doc = self._run_cli(["doctor"])
        self.assertEqual(code_doc, 0)
        self.assertIn("benchy doctor", out_doc)

        code_fail, _ = self._run_cli(["run", "--cmd", f'"{py}" -c "import sys; sys.exit(1)"', "--runs", "1", "--warmup", "0"])
        self.assertEqual(code_fail, 1)

        with tempfile.TemporaryDirectory() as tmp:
            # check terminal, markdown, json
            base = Path(tmp) / "base.json"
            self._run_cli(["run", "--cmd", pass_cmd, "--runs", "2", "--warmup", "0", "--save-baseline", str(base), "--json"])
            for fmt in ("terminal", "markdown", "json"):
                code_c, out_c = self._run_cli(
                    ["check", "--baseline", str(base), "--cmd", pass_cmd, "--runs", "2", "--warmup", "0", "--threshold", "500", "--format", fmt]
                )
                self.assertEqual(code_c, 0)
                self.assertTrue(out_c.strip())

            # suite terminal, markdown, pr + invalid suite configs
            stdin_file = Path(tmp) / "in.txt"
            stdin_file.write_text("hello", encoding="utf-8")
            cfg = Path(tmp) / "suite.json"
            cfg.write_text(
                json.dumps(
                    {
                        "benchmarks": [
                            {"name": "ok", "cmd": pass_cmd, "runs": 2, "warmup": 0, "stdin": str(stdin_file), "max_mean_ms": 5000}
                        ]
                    }
                ),
                encoding="utf-8",
            )
            for fmt in ("terminal", "markdown", "pr"):
                code_s, out_s = self._run_cli(["suite", "--config", str(cfg), "--format", fmt])
                self.assertEqual(code_s, 0)
                self.assertTrue(out_s.strip())

            for bad_payload in (
                {"benchmarks": "nope"},
                {"benchmarks": ["not-a-dict"]},
                {"benchmarks": [{"cmd": pass_cmd}]},
                {"benchmarks": [{"name": "x"}]},
                {"benchmarks": [{"name": "x", "cmd": pass_cmd, "runs": 0}]},
                {"benchmarks": [{"name": "x", "cmd": pass_cmd, "timeout": -1}]},
                {"benchmarks": [{"name": "x", "cmd": pass_cmd, "stdin": str(Path(tmp) / "missing.txt")}]},
            ):
                bad_cfg = Path(tmp) / "bad_suite.json"
                bad_cfg.write_text(json.dumps(bad_payload), encoding="utf-8")
                code_b, _ = self._run_cli(["suite", "--config", str(bad_cfg)])
                self.assertEqual(code_b, 2)

            # compare + bisect via CLI
            repo = Path(tmp) / "repo"
            repo.mkdir()
            def _g(args: list[str]) -> str:
                p = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, check=True)
                return p.stdout.strip()

            _g(["init"])
            _g(["checkout", "-B", "main"])
            _g(["config", "user.email", "t@benchy.dev"])
            _g(["config", "user.name", "benchy"])
            _g(["config", "commit.gpgsign", "false"])
            work = repo / "w.py"
            shas: list[str] = []
            for idx, slp in enumerate((0.001, 0.12)):
                work.write_text(f"import time; time.sleep({slp})\n# {idx}\n", encoding="utf-8")
                _g(["add", "w.py"])
                _g(["commit", "-m", f"c{idx}"])
                shas.append(_g(["rev-parse", "HEAD"]))

            for fmt in ("terminal", "markdown", "pr", "json"):
                code_cmp, out_cmp = self._run_cli(
                    [
                        "compare",
                        shas[0],
                        shas[0],
                        "--repo",
                        str(repo),
                        "--cmd",
                        f'"{py}" w.py',
                        "--runs",
                        "2",
                        "--warmup",
                        "0",
                        "--threshold",
                        "500",
                        "--format",
                        fmt,
                    ]
                )
                self.assertEqual(code_cmp, 0)
                self.assertTrue(out_cmp.strip())

            code_bi, out_bi = self._run_cli(
                [
                    "bisect",
                    shas[0],
                    shas[1],
                    "--repo",
                    str(repo),
                    "--cmd",
                    f'"{py}" w.py',
                    "--runs",
                    "8",
                    "--warmup",
                    "1",
                    "--threshold",
                    "35",
                ]
            )
            self.assertEqual(code_bi, 0)
            self.assertIn("benchy bisect:", out_bi)

            code_bi_j, out_bi_j = self._run_cli(
                [
                    "bisect",
                    shas[0],
                    shas[1],
                    "--repo",
                    str(repo),
                    "--cmd",
                    f'"{py}" w.py',
                    "--runs",
                    "8",
                    "--warmup",
                    "1",
                    "--threshold",
                    "35",
                    "--json",
                ]
            )
            self.assertEqual(code_bi_j, 0)
            self.assertEqual(json.loads(out_bi_j)["first_bad_commit"], shas[1])

if __name__ == "__main__":
    unittest.main()
