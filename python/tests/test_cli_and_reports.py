"""CLI contract, report formats, baseline/suite, and zero-dependency tests."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import tomllib
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from benchy.cli import main
from benchy.reporter import sparkline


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
                    "4",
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
            slow_cmd = f'"{sys.executable}" -c "import time; time.sleep(0.025)"'
            code2, pr_out = self._run_cli(
                [
                    "check",
                    "--baseline",
                    str(base_json),
                    "--cmd",
                    slow_cmd,
                    "--runs",
                    "5",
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

        code_demo, out_demo = self._run_cli(["demo", "--runs", "4", "--warmup", "1", "--json"])
        self.assertEqual(code_demo, 0)
        demo_data = json.loads(out_demo)
        self.assertEqual(demo_data["mode"], "demo")
        self.assertEqual(demo_data["comparison"]["verdict"], "REGRESSION")

        self.assertEqual(len(sparkline([1.0, 2.0, 3.0, 2.0, 5.0])), 5)
        self.assertEqual(sparkline([4.0, 4.0, 4.0]), "▄▄▄")


if __name__ == "__main__":
    unittest.main()
