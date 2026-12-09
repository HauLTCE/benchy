"""Property-based, boundary, and adversarial fuzz tests for benchy (Python)."""

from __future__ import annotations

import math
import unittest

from benchy.cli import _parse_diff_cmd
from benchy.cli import main as cli_main
from benchy.reporter import (
    export_csv,
    format_compare_markdown,
    format_run_markdown,
    render_svg_badge,
    sparkline,
)
from benchy.stats import (
    SPEEDUP_CAP,
    ZERO_BASE_DELTA_CAP,
    compare_samples,
    detect_bimodality,
    detect_outliers,
    estimate_complexity,
    mann_whitney_u,
    mean,
    percentile,
    round_half_away,
    sample_variance,
    summarize,
    welch_t_test,
)


class TestStatsPropertiesFuzz(unittest.TestCase):
    pass


class TestReporterAndCliFuzz(unittest.TestCase):
    pass


def _make_round_test(val: float, digits: int):
    def _test(self: unittest.TestCase) -> None:
        r = round_half_away(val, digits)
        self.assertTrue(math.isfinite(r))
        if math.isfinite(val) and val != 0.0:
            if val > 0:
                self.assertGreaterEqual(r, 0.0)
            else:
                self.assertLessEqual(r, 0.0)
        else:
            self.assertEqual(r, 0.0)

    return _test


for _idx, (_v, _d) in enumerate(
    [
        (v, d)
        for v in [
            0.0, -0.0, 0.5, -0.5, 1.5, -1.5, 2.5, -2.5, 0.125, -0.125,
            1e-9, -1e-9, 1234.56789, -1234.56789, float("nan"), float("inf"), float("-inf"),
        ]
        for d in [0, 1, 2, 4]
    ][:50]
):
    setattr(TestStatsPropertiesFuzz, f"test_round_half_away_{_idx:03d}", _make_round_test(_v, _d))


def _make_percentile_test(arr: list[float], p: float):
    def _test(self: unittest.TestCase) -> None:
        sv = sorted(arr)
        res = percentile(sv, p)
        self.assertTrue(math.isfinite(res))
        self.assertGreaterEqual(res, sv[0] - 1e-12)
        self.assertLessEqual(res, sv[-1] + 1e-12)

    return _test


for _idx, (_arr, _p) in enumerate(
    [
        (arr, p)
        for arr in [
            [1.0],
            [1.0, 2.0],
            [1.0, 2.0, 3.0, 4.0, 5.0],
            [-10.0, -5.0, 0.0, 5.0, 10.0],
            [3.0, 3.0, 3.0, 3.0],
            [0.001, 0.002, 0.004, 0.008, 0.016, 0.032],
        ]
        for p in [-50.0, 0.0, 10.0, 25.0, 50.0, 75.0, 95.0, 99.0, 100.0, 200.0]
    ][:50]
):
    setattr(TestStatsPropertiesFuzz, f"test_percentile_bounds_{_idx:03d}", _make_percentile_test(_arr, _p))


def _make_welford_test(offset: float, scale: float, n: int):
    def _test(self: unittest.TestCase) -> None:
        vals = [offset + scale * i for i in range(n)]
        expected_mean = offset + scale * (n - 1) / 2.0
        self.assertAlmostEqual(mean(vals), expected_mean, delta=max(1e-6, abs(expected_mean) * 1e-9))
        v = sample_variance(vals)
        self.assertGreaterEqual(v, 0.0)
        if n >= 2:
            expected_var = (scale ** 2) * n * (n + 1) / 12.0
            self.assertAlmostEqual(v, expected_var, delta=max(1e-6, abs(expected_var) * 1e-6))

    return _test


for _idx, (_off, _sc, _n) in enumerate(
    [
        (off, sc, n)
        for off in [0.0, 1e6, 1e9, -1e6]
        for sc in [1.0, 0.01, 100.0]
        for n in [1, 2, 5, 12]
    ][:40]
):
    setattr(TestStatsPropertiesFuzz, f"test_welford_precision_{_idx:03d}", _make_welford_test(_off, _sc, _n))


def _make_stat_symmetry_test(a: list[float], b: list[float]):
    def _test(self: unittest.TestCase) -> None:
        t1, p1 = welch_t_test(a, b)
        t2, p2 = welch_t_test(b, a)
        self.assertTrue(math.isfinite(t1) and math.isfinite(p1))
        self.assertAlmostEqual(t1, -t2, places=9)
        self.assertAlmostEqual(p1, p2, places=9)
        self.assertGreaterEqual(p1, 0.0)
        self.assertLessEqual(p1, 1.0)

        u1, mp1 = mann_whitney_u(a, b)
        u2, mp2 = mann_whitney_u(b, a)
        self.assertAlmostEqual(u1, u2, places=9)
        self.assertAlmostEqual(mp1, mp2, places=9)
        self.assertGreaterEqual(mp1, 0.0)
        self.assertLessEqual(mp1, 1.0)

    return _test


_SAMPLE_PAIRS = [
    ([1.0, 2.0, 3.0], [4.0, 5.0, 6.0]),
    ([1.0, 1.0, 1.0, 1.0], [1.0, 1.0, 1.0, 1.0]),
    ([1.0, 1.0, 1.0, 1.0], [2.0, 2.0, 2.0, 2.0]),
    ([10.0, 10.2, 9.8, 10.1, 9.9], [10.0, 10.1, 9.9, 10.2, 9.8]),
    ([1.0, 2.0, 2.0, 3.0, 3.0, 4.0], [2.0, 3.0, 3.0, 4.0, 5.0, 6.0]),
    ([5.0, 5.1, 5.2, 5.3, 5.4, 5.5, 5.6], [15.0, 15.1, 15.2, 15.3, 15.4, 15.5, 15.6]),
    ([100.0, 101.0, 99.0, 100.5, 99.5], [100.1, 100.9, 99.1, 100.4, 99.6]),
    ([1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 11.0, 12.0, 13.0], [14.0, 15.0, 16.0, 17.0, 18.0, 19.0, 20.0, 21.0, 22.0, 23.0, 24.0, 25.0, 26.0]),
    ([1.0], [2.0, 3.0]),
    ([0.0, 0.0, 0.0], [0.0, 0.0, 0.0]),
]
for _idx in range(60):
    _a, _b = _SAMPLE_PAIRS[_idx % len(_SAMPLE_PAIRS)]
    _scale = 1.0 + (_idx // len(_SAMPLE_PAIRS)) * 0.5
    setattr(
        TestStatsPropertiesFuzz,
        f"test_welch_mw_symmetry_{_idx:03d}",
        _make_stat_symmetry_test([x * _scale for x in _a], [x * _scale for x in _b]),
    )


def _make_gate_test(thresh: float, alpha: float, exp: float | None, mem_inc: float | None, size_inc: float | None):
    def _test(self: unittest.TestCase) -> None:
        base = [10.0, 10.1, 9.9, 10.0, 10.2, 9.8]
        cand = [13.0, 13.1, 12.9, 13.0, 13.2, 12.8]
        res = compare_samples(
            base,
            cand,
            threshold_pct=thresh,
            alpha=alpha,
            expect_faster_pct=exp,
            baseline_mem_kb=100.0,
            candidate_mem_kb=120.0,
            max_mem_increase_pct=mem_inc,
            baseline_size_bytes=100,
            candidate_size_bytes=120,
            max_size_increase_pct=size_inc,
        )
        self.assertIn(res.verdict, {"PASS", "REGRESSION", "IMPROVEMENT", "INCONCLUSIVE", "FAILED_EXPECTATION"})
        self.assertTrue(math.isfinite(res.delta_pct))
        self.assertTrue(math.isfinite(res.speedup))
        self.assertLessEqual(res.speedup, SPEEDUP_CAP)
        self.assertLessEqual(abs(res.delta_pct), ZERO_BASE_DELTA_CAP)

    return _test


for _idx, (_t, _al, _ex, _mi, _si) in enumerate(
    [
        (t, al, ex, mi, si)
        for t in [1.0, 5.0, 50.0]
        for al in [0.01, 0.05]
        for ex in [None, 10.0]
        for mi in [None, 10.0, 50.0]
        for si in [None, 10.0]
    ][:72]
):
    setattr(TestStatsPropertiesFuzz, f"test_compare_gate_matrix_{_idx:03d}", _make_gate_test(_t, _al, _ex, _mi, _si))


def _make_summary_test(vals: list[float]):
    def _test(self: unittest.TestCase) -> None:
        st = summarize(vals)
        self.assertEqual(st.count, len([v for v in vals if math.isfinite(v)]))
        if st.count > 0:
            self.assertLessEqual(st.min_ms, st.p50_ms)
            self.assertLessEqual(st.p50_ms, st.max_ms)
            self.assertLessEqual(st.p95_ms, st.p99_ms + 1e-4)
        outs = detect_outliers(vals)
        for i in outs:
            self.assertGreaterEqual(i, 0)
            self.assertLess(i, len(vals))
        _ = detect_bimodality(vals)

    return _test


for _idx in range(40):
    _vals = [float((i * 7 + _idx) % 19) + 1.0 for i in range((_idx % 12) + 1)]
    if _idx % 5 == 0:
        _vals.append(500.0)
    setattr(TestStatsPropertiesFuzz, f"test_summarize_outliers_bimodal_{_idx:03d}", _make_summary_test(_vals))


def _make_complexity_test(fn, expected: str):
    def _test(self: unittest.TestCase) -> None:
        pts = [(float(n), float(fn(n))) for n in [10, 20, 40, 80, 160]]
        label, r2 = estimate_complexity(pts)
        self.assertEqual(label, expected)
        self.assertGreaterEqual(r2, 0.95)

    return _test


_CURVES = [
    (lambda n: 5.0, "~O(1)"),
    (lambda n: math.log2(n + 1), "~O(log n)"),
    (lambda n: 2.0 * n, "~O(n)"),
    (lambda n: n * math.log2(n + 1), "~O(n log n)"),
    (lambda n: 0.5 * n * n, "~O(n^2)"),
    (lambda n: 0.01 * n * n * n, "~O(n^3)"),
]
for _idx in range(36):
    _fn, _exp = _CURVES[_idx % len(_CURVES)]
    _mult = 1.0 + (_idx // len(_CURVES)) * 0.25
    setattr(
        TestStatsPropertiesFuzz,
        f"test_complexity_curve_{_idx:03d}",
        _make_complexity_test((lambda f, m: (lambda n: f(n) * m))(_fn, _mult), _exp),
    )


def _make_svg_csv_md_test(label: str, delta: float, verdict: str):
    def _test(self: unittest.TestCase) -> None:
        svg = render_svg_badge(label, delta, verdict)
        self.assertTrue(svg.startswith("<svg"))
        self.assertTrue(svg.endswith("</svg>"))
        self.assertNotIn("<script>", svg)

        csv = export_csv({label: [1.0, 2.0, float("nan")]})
        self.assertTrue(csv.startswith("label,run_index,wall_ms\n"))
        self.assertNotIn("\r\n", csv)

        sp = sparkline([1.0, 2.0, 3.0, delta if math.isfinite(delta) else 0.0])
        self.assertEqual(len(sp), 4)

        md_run = format_run_markdown(
            {
                "label": label,
                "stats": {"count": 4, "mean_ms": 1.0, "p50_ms": 1.0, "p95_ms": 1.0, "p99_ms": 1.0, "stddev_ms": 0.0, "cv_pct": 0.0},
            }
        )
        self.assertIn("benchy run:", md_run)

        md_cmp = format_compare_markdown(
            {
                "mode": "compare",
                "baseline": {"label": label, "stats": {"mean_ms": 1.0, "p50_ms": 1.0, "p95_ms": 1.0}},
                "candidate": {"label": "cand", "stats": {"mean_ms": 2.0, "p50_ms": 2.0, "p95_ms": 2.0}},
                "comparison": {
                    "delta_pct": 100.0,
                    "p50_delta_pct": 100.0,
                    "speedup": 0.5,
                    "welch_p": 0.01,
                    "mann_whitney_p": 0.01,
                    "effect_size_d": 2.0,
                    "verdict": verdict,
                    "reason": "test",
                },
            }
        )
        self.assertIn("benchy verdict:", md_cmp)

    return _test


_ADVERSARIAL_LABELS = [
    "simple",
    "<script>alert(1)</script>",
    "=CMD()|'/C calc'!A0",
    "+1+1",
    "-2+3",
    "@SUM(1,2)",
    "a|b`c\\d&e\"f'g",
    "unicode_🚀_label_exceeding_twenty_eight_characters_long",
    "\tindented",
    "normal_v1.2-rc1",
]
_VERDICTS = ["PASS", "IMPROVEMENT", "INCONCLUSIVE", "REGRESSION", "FAILED_EXPECTATION", "OTHER"]
for _idx in range(50):
    _lbl = _ADVERSARIAL_LABELS[_idx % len(_ADVERSARIAL_LABELS)]
    _vrd = _VERDICTS[_idx % len(_VERDICTS)]
    _dlt = [0.0, 12.34, -45.6, float("nan"), float("inf")][_idx % 5]
    setattr(TestReporterAndCliFuzz, f"test_reporter_adversarial_{_idx:03d}", _make_svg_csv_md_test(_lbl, _dlt, _vrd))


def _make_cli_invalid_test(argv: list[str]):
    def _test(self: unittest.TestCase) -> None:
        rc = cli_main(argv)
        self.assertEqual(rc, 2)

    return _test


_INVALID_CLIS = [
    ["unknown-sub"],
    ["run"],
    ["compare"],
    ["compare", "main"],
    ["diff"],
    ["diff", "--cmd", "echo 1"],
    ["bisect"],
    ["bisect", "HEAD~1"],
    ["check"],
    ["check", "--baseline", "a.json"],
    ["run", "--cmd", "echo 1", "--runs", "0"],
    ["run", "--cmd", "echo 1", "--runs", "-5"],
    ["run", "--cmd", "echo 1", "--warmup", "-1"],
    ["run", "--cmd", "echo 1", "--timeout", "0"],
    ["run", "--cmd", "echo 1", "--timeout", "-1"],
    ["run", "--cmd", "echo 1", "--timeout", "nan"],
    ["run", "--cmd", "echo 1", "--ops", "0"],
    ["run", "--cmd", "echo 1", "--max-runs", "0"],
    ["run", "--cmd", "echo 1", "--target-ci", "0"],
    ["run", "--cmd", "echo 1", "--format", "xml"],
    ["compare", "a", "b", "--cmd", "echo 1", "--threshold", "-1"],
    ["compare", "a", "b", "--cmd", "echo 1", "--alpha", "0"],
    ["compare", "a", "b", "--cmd", "echo 1", "--alpha", "1"],
    ["compare", "a", "b", "--cmd", "echo 1", "--expect-faster", "0"],
    ["compare", "a", "b", "--cmd", "echo 1", "--max-mem-increase", "-1"],
    ["compare", "a", "b", "--cmd", "echo 1", "--max-size-increase", "-1"],
    ["run", "--cmd", "echo 1", "--param", "n=1"],
    ["run", "--cmd", "echo 1", "--param", "n=1,2"],
    ["run", "--cmd", "echo {n}", "--param", "n=1,2;rm"],
    ["run", "--cmd", "echo {n}", "--param", "n=1,2|cat"],
    ["run", "--cmd", "echo {n}", "--param", "n=1,2&id"],
    ["run", "--cmd", "echo {n}", "--param", "n=1,2$HOME"],
    ["run", "--cmd", "echo {n}", "--param", "n=1,2", "--badge", "b.svg"],
    ["run", "--cmd", "echo {n}", "--param", "n=1,2", "--history", "h.jsonl"],
    ["run", "--cmd", "echo {n}", "--param", "n=1,2", "--save-baseline", "b.json"],
    ["run", "--cmd", "echo 1", "--metric-regex", "[unclosed"],
    ["suite", "--config", "/nonexistent_path_xyz/benchy.json"],
    ["check", "--baseline", "/nonexistent_path_xyz/base.json", "--cmd", "echo 1"],
    ["run", "--cmd", "echo 1", "--unknown-flag-xyz"],
    ["doctor", "--format", "pr"],
]
for _idx, _argv in enumerate(_INVALID_CLIS):
    setattr(TestReporterAndCliFuzz, f"test_cli_invalid_exit_2_{_idx:03d}", _make_cli_invalid_test(_argv))


def _make_diff_label_test(raw: str, idx: int, expected_label: str):
    def _test(self: unittest.TestCase) -> None:
        lbl, _ = _parse_diff_cmd(raw, idx)
        self.assertEqual(lbl, expected_label)

    return _test


_DIFF_CASES = [
    ("fast=echo 1", 0, "fast"),
    ("v1.2-rc1=echo 2", 1, "v1.2-rc1"),
    ("FOO=1 echo 1", 0, "cmd1"),
    ("BAR_BAZ=xyz ./app", 2, "cmd3"),
    ("echo a=b", 0, "cmd1"),
    ("A1_B2=1 ./run", 1, "cmd2"),
    ("algo_v2=./run", 0, "algo_v2"),
    ("123=echo 1", 0, "cmd1"),
    ("=echo 1", 0, "cmd1"),
    ("a=", 0, "cmd1"),
]
for _idx, (_raw, _i, _exp) in enumerate(_DIFF_CASES):
    setattr(TestReporterAndCliFuzz, f"test_diff_label_heuristic_{_idx:03d}", _make_diff_label_test(_raw, _i, _exp))


if __name__ == "__main__":
    unittest.main()
