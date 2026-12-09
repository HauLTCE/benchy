"""Adversarial statistical tests for benchy.stats."""

from __future__ import annotations

import math
import unittest

from benchy.stats import (
    compare_samples,
    detect_bimodality,
    detect_outliers,
    estimate_complexity,
    mann_whitney_u,
    percentile,
    summarize,
    welch_t_test,
)


class TestStatsAdversarial(unittest.TestCase):
    def test_empty_and_single_sample(self) -> None:
        empty = summarize([])
        self.assertEqual(empty.count, 0)
        self.assertEqual(empty.mean_ms, 0.0)
        single = summarize([42.5])
        self.assertEqual(single.count, 1)
        self.assertEqual(single.p50_ms, 42.5)
        self.assertEqual(single.stddev_ms, 0.0)

    def test_zero_variance_no_nan(self) -> None:
        a = [10.0] * 10
        b = [10.0] * 10
        t, p = welch_t_test(a, b)
        self.assertFalse(math.isnan(t) or math.isnan(p))
        self.assertEqual(p, 1.0)
        cmp = compare_samples(a, b)
        self.assertEqual(cmp.verdict, "PASS")

        # Zero variance but distinct means -> significant regression
        c = [12.0] * 10
        cmp2 = compare_samples(a, c)
        self.assertEqual(cmp2.verdict, "REGRESSION")
        self.assertEqual(cmp2.welch_p, 0.0)

    def test_tiny_samples_n2_n3(self) -> None:
        t, p = welch_t_test([10.0], [20.0])
        self.assertEqual(p, 1.0)
        cmp = compare_samples([10.0, 10.1], [10.2, 10.1], threshold_pct=5.0)
        self.assertEqual(cmp.verdict, "PASS")

    def test_noisy_large_delta_is_inconclusive(self) -> None:
        # Mean differs by ~20%, but huge variance makes p >= 0.05
        a = [5.0, 35.0, 8.0, 32.0, 10.0, 30.0]
        b = [6.0, 44.0, 9.0, 40.0, 11.0, 38.0]
        cmp = compare_samples(a, b, threshold_pct=5.0, alpha=0.05)
        self.assertEqual(cmp.verdict, "INCONCLUSIVE")
        self.assertFalse(cmp.significant)

    def test_threshold_boundaries(self) -> None:
        a = [100.0, 100.1, 99.9, 100.0, 100.2, 99.8, 100.0, 100.1]
        just_under = [104.5, 104.6, 104.4, 104.5, 104.7, 104.3, 104.5, 104.6]
        just_over = [105.5, 105.6, 105.4, 105.5, 105.7, 105.3, 105.5, 105.6]
        self.assertEqual(compare_samples(a, just_under, threshold_pct=5.0).verdict, "PASS")
        self.assertEqual(compare_samples(a, just_over, threshold_pct=5.0).verdict, "REGRESSION")

    def test_expect_faster_gate_pass_and_fail(self) -> None:
        slow = [20.0, 20.1, 19.9, 20.2, 19.8, 20.0, 20.1, 19.9]
        slightly_faster = [19.2, 19.1, 19.3, 19.2, 19.0, 19.2, 19.1, 19.3]
        much_faster = [15.0, 15.1, 14.9, 15.2, 14.8, 15.0, 15.1, 14.9]
        self.assertEqual(
            compare_samples(slow, slightly_faster, expect_faster_pct=15.0).verdict,
            "FAILED_EXPECTATION",
        )
        self.assertEqual(
            compare_samples(slow, much_faster, expect_faster_pct=15.0).verdict,
            "IMPROVEMENT",
        )

    def test_memory_and_size_regression_gates(self) -> None:
        same = [10.0, 10.1, 9.9, 10.0, 10.1, 9.9]
        mem_reg = compare_samples(
            same, same, baseline_mem_kb=1000.0, candidate_mem_kb=1300.0, max_mem_increase_pct=10.0
        )
        self.assertEqual(mem_reg.verdict, "REGRESSION")
        self.assertEqual(mem_reg.mem_delta_pct, 30.0)

        size_reg = compare_samples(
            same, same, baseline_size_bytes=1000, candidate_size_bytes=1250, max_size_increase_pct=10.0
        )
        self.assertEqual(size_reg.verdict, "REGRESSION")
        self.assertEqual(size_reg.size_delta_pct, 25.0)

    def test_mann_whitney_outlier_resilience(self) -> None:
        # One massive outlier in a; Mann-Whitney still distinguishes distributions cleanly
        a = [10.0, 10.1, 9.9, 10.2, 9.8, 10.0, 10.1, 9.9, 10.0, 500.0]
        b = [20.0, 20.1, 19.9, 20.2, 19.8, 20.0, 20.1, 19.9, 20.0, 20.2]
        _, mw_p = mann_whitney_u(a, b)
        self.assertLess(mw_p, 0.05)

    def test_outlier_and_bimodal_detection(self) -> None:
        with_outlier = [10.0, 10.2, 9.9, 10.1, 10.0, 9.8, 10.1, 55.0]
        self.assertIn(7, detect_outliers(with_outlier))
        bimodal = [5.0, 5.1, 4.9, 5.0, 5.2, 40.0, 41.0, 39.5, 40.5, 40.2]
        self.assertTrue(detect_bimodality(bimodal))
        unimodal = [10.0, 10.1, 10.2, 9.9, 9.8, 10.0, 10.1, 9.9, 10.2, 10.0]
        self.assertFalse(detect_bimodality(unimodal))

    def test_percentile_and_complexity_estimator(self) -> None:
        self.assertEqual(percentile([1.0, 2.0, 3.0, 4.0, 5.0], 50.0), 3.0)
        const_label, _ = estimate_complexity([(10, 5.0), (100, 5.1), (1000, 5.0), (10000, 5.2)])
        self.assertEqual(const_label, "~O(1)")
        lin_label, r2_lin = estimate_complexity([(10, 10.0), (20, 20.0), (40, 40.0), (80, 80.0)])
        self.assertEqual(lin_label, "~O(n)")
        self.assertGreater(r2_lin, 0.99)
        quad_label, r2_quad = estimate_complexity([(10, 1.0), (20, 4.0), (40, 16.0), (80, 64.0)])
        self.assertEqual(quad_label, "~O(n^2)")
        self.assertGreater(r2_quad, 0.99)


if __name__ == "__main__":
    unittest.main()
