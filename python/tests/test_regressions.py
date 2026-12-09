"""Regression test suite covering statistical, runner, git, CLI, and reporter fixes."""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from benchy.cli import _parse_diff_cmd
from benchy.cli import main as cli_main
from benchy.reporter import (
    export_csv,
    format_compare_markdown,
    format_compare_terminal,
    render_svg_badge,
    sparkline,
)
from benchy.stats import (
    SPEEDUP_CAP,
    ZERO_BASE_DELTA_CAP,
    compare_samples,
    detect_bimodality,
    estimate_complexity,
    mann_whitney_u,
    mean,
    percentile,
    round_half_away,
    sample_variance,
    welch_t_test,
)


class TestStatsRegressions(unittest.TestCase):
    def test_welford_large_offset_precision(self) -> None:
        base = 1e9
        vals = [base + 1.0, base + 2.0, base + 3.0, base + 4.0, base + 5.0]
        self.assertAlmostEqual(mean(vals), base + 3.0, places=6)
        self.assertAlmostEqual(sample_variance(vals), 2.5, places=6)

    def test_percentile_clamps_out_of_range(self) -> None:
        sv = [1.0, 2.0, 3.0, 4.0]
        self.assertEqual(percentile(sv, -10.0), 1.0)
        self.assertEqual(percentile(sv, 150.0), 4.0)

    def test_round_half_away_symmetry(self) -> None:
        self.assertEqual(round_half_away(2.5, 0), 3.0)
        self.assertEqual(round_half_away(3.5, 0), 4.0)
        self.assertEqual(round_half_away(-2.5, 0), -3.0)
        self.assertEqual(round_half_away(float("nan"), 2), 0.0)

    def test_exact_mann_whitney_small_samples(self) -> None:
        a = [1.0, 2.0, 3.0, 4.0, 5.0]
        b = [6.0, 7.0, 8.0, 9.0, 10.0]
        u, p = mann_whitney_u(a, b)
        self.assertEqual(u, 0.0)
        self.assertAlmostEqual(p, 2.0 / 252.0, places=6)

    def test_welch_extreme_t_and_lgamma_stability(self) -> None:
        a = [1.0, 1.001, 0.999, 1.0, 1.001]
        b = [100.0, 100.001, 99.999, 100.0, 100.001]
        t_stat, p_val = welch_t_test(a, b)
        self.assertGreater(t_stat, 100.0)
        self.assertGreaterEqual(p_val, 0.0)
        self.assertLess(p_val, 1e-6)

    def test_zero_baseline_and_speedup_caps_are_finite(self) -> None:
        res = compare_samples([0.0, 0.0, 0.0], [5.0, 5.1, 4.9])
        self.assertEqual(res.delta_pct, ZERO_BASE_DELTA_CAP)
        self.assertTrue(math.isfinite(res.speedup))

        res2 = compare_samples([5.0, 5.1, 4.9], [0.0, 0.0, 0.0])
        self.assertEqual(res2.speedup, SPEEDUP_CAP)
        self.assertTrue(math.isfinite(res2.delta_pct))

    def test_independent_gates_combine_reasons(self) -> None:
        fast = [10.0, 10.1, 9.9, 10.0, 10.2, 9.8]
        slow = [15.0, 15.1, 14.9, 15.0, 15.2, 14.8]
        res = compare_samples(
            fast,
            slow,
            threshold_pct=5.0,
            alpha=0.05,
            baseline_mem_kb=1000.0,
            candidate_mem_kb=1500.0,
            max_mem_increase_pct=10.0,
            baseline_size_bytes=1000,
            candidate_size_bytes=1300,
            max_size_increase_pct=5.0,
        )
        self.assertEqual(res.verdict, "REGRESSION")
        self.assertIn("Peak RSS", res.reason)
        self.assertIn("Tracked artifact size", res.reason)
        self.assertIn("Slowdown", res.reason)

    def test_complexity_cubic_distinct_n_and_negative_slopes(self) -> None:
        cubic = [(10.0, 1.0), (20.0, 8.0), (40.0, 64.0), (80.0, 512.0)]
        label, r2 = estimate_complexity(cubic)
        self.assertEqual(label, "~O(n^3)")
        self.assertGreater(r2, 0.99)

        dup = [(10.0, 1.0), (10.0, 2.0), (20.0, 4.0)]
        self.assertEqual(estimate_complexity(dup)[0], "insufficient-data")

        decreasing = [(10.0, 50.0), (20.0, 30.0), (40.0, 10.0)]
        self.assertEqual(estimate_complexity(decreasing), ("~O(1)", 0.0))

    def test_bimodality_true_and_false(self) -> None:
        bimodal = [5.0, 5.1, 4.9, 5.0, 5.2, 40.0, 41.0, 39.5, 40.5, 40.2]
        self.assertTrue(detect_bimodality(bimodal))
        unimodal = [10.0, 10.2, 10.1, 9.9, 10.3, 9.8, 10.0, 10.1, 9.95, 10.05]
        self.assertFalse(detect_bimodality(unimodal))


class TestReporterAndCliRegressions(unittest.TestCase):
    def test_svg_escaping_truncation_and_unknown_color(self) -> None:
        svg = render_svg_badge("<script>&\"'very_long_label_exceeding_twenty_eight_chars", 1.5, "UNKNOWN")
        self.assertNotIn("<script>", svg)
        self.assertIn("&lt;script&gt;", svg)
        self.assertIn("#57606a", svg)

    def test_csv_formula_sanitization_and_lf(self) -> None:
        csv_text = export_csv({"=SUM(A1)": [1.2345], "+cmd": [2.0]})
        self.assertIn("'=SUM(A1)", csv_text)
        self.assertIn("'+cmd", csv_text)
        self.assertNotIn("\r\n", csv_text)

    def test_markdown_escaping_and_dynamic_mode_header(self) -> None:
        payload = {
            "mode": "check",
            "baseline": {"label": "a|b`c", "stats": {"mean_ms": 10.0, "p50_ms": 10.0, "p95_ms": 11.0}},
            "candidate": {"label": "d|e", "stats": {"mean_ms": 12.0, "p50_ms": 12.0, "p95_ms": 13.0}},
            "comparison": {
                "delta_pct": 20.0,
                "p50_delta_pct": 20.0,
                "speedup": 0.833,
                "welch_p": 0.001,
                "mann_whitney_p": 0.002,
                "effect_size_d": 2.5,
                "verdict": "REGRESSION",
                "reason": "Slowdown",
                "mem_delta_pct": 5.0,
                "size_delta_pct": 2.0,
            },
        }
        term = format_compare_terminal(payload)
        self.assertTrue(term.startswith("benchy check:"))
        md = format_compare_markdown(payload)
        self.assertIn(r"a\|b\`c", md)
        self.assertIn("Effect size (d)", md)
        self.assertEqual(len(sparkline([1.0, 2.0, 3.0, 4.0])), 4)

    def test_cli_validation_and_diff_env_var_heuristic(self) -> None:
        py = sys.executable
        # Reject invalid numeric/range flags
        self.assertEqual(cli_main(["run", "--cmd", f'"{py}" -c "pass"', "--runs", "0"]), 2)
        self.assertEqual(cli_main(["run", "--cmd", f'"{py}" -c "pass"', "--timeout", "-2"]), 2)
        self.assertEqual(cli_main(["run", "--cmd", f'"{py}" -c "pass"', "--param", "n=1,2;id"]), 2)

        # Ensure FOO=1 command is NOT split as label="FOO"
        self.assertEqual(_parse_diff_cmd("FOO=1 echo hi", 0), ("cmd1", "FOO=1 echo hi"))
        env_cmd = (
            f'set FOO=1 && "{py}" -c "pass"'
            if os.name == "nt"
            else f'FOO=1 "{py}" -c "pass"'
        )
        with tempfile.TemporaryDirectory() as td:
            p = subprocess.run(
                [
                    py,
                    "-m",
                    "benchy",
                    "diff",
                    "--cmd",
                    env_cmd,
                    "--cmd",
                    f'fast="{py}" -c "pass"',
                    "--runs",
                    "2",
                    "--warmup",
                    "0",
                    "--threshold",
                    "500",
                    "--json",
                ],
                cwd=td,
                env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
                capture_output=True,
                text=True,
            )
            self.assertEqual(p.returncode, 0, p.stderr)
            data = json.loads(p.stdout)
            self.assertEqual([e["label"] for e in data["entries"]], ["cmd1", "fast"])


if __name__ == "__main__":
    unittest.main()
