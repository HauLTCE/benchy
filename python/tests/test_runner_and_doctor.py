"""Tests for subprocess runner, interleaving, metrics, hooks, timeouts, and doctor."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

from benchy.doctor import run_doctor
from benchy.runner import (
    BenchmarkCommandError,
    RunOptions,
    run_benchmark,
    run_interleaved,
)


class TestRunnerAndDoctor(unittest.TestCase):
    def test_nonzero_exit_fails_unless_ignored(self) -> None:
        cmd = f'"{sys.executable}" -c "import sys; sys.exit(3)"'
        with self.assertRaises(BenchmarkCommandError):
            run_benchmark("fail", cmd, RunOptions(runs=2, warmup=0))

        res = run_benchmark("ignored", cmd, RunOptions(runs=3, warmup=0, ignore_failure=True))
        self.assertEqual(res.failed_runs, 3)
        self.assertEqual(res.stats.count, 3)

    def test_timeout_kills_hung_command(self) -> None:
        cmd = f'"{sys.executable}" -c "import time; time.sleep(5)"'
        with self.assertRaises(BenchmarkCommandError) as ctx:
            run_benchmark("hang", cmd, RunOptions(runs=1, warmup=0, timeout_s=0.15))
        self.assertIn("timed out", str(ctx.exception))

    def test_prepare_stdin_ops_metric_regex_and_track_size(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            marker = tmp_path / "prep.txt"
            out_file = tmp_path / "artifact.bin"
            prepare_cmd = f'"{sys.executable}" -c "from pathlib import Path; Path(r\'{marker}\').write_text(\'ok\')"'
            cmd = (
                f'"{sys.executable}" -c "'
                f"import sys; data=sys.stdin.read(); "
                f"open(r'{out_file}', 'wb').write(b'x'*256); "
                f"print('rate=1234.5 tok/s len=' + str(len(data)))\""
            )
            opts = RunOptions(
                runs=3,
                warmup=1,
                prepare=prepare_cmd,
                stdin_bytes=b"hello-benchy",
                ops=1000,
                metric_regex=r"rate=([0-9.]+)\s+tok/s",
                track_size=str(out_file),
            )
            res = run_benchmark("full", cmd, opts)
            self.assertTrue(marker.exists())
            self.assertEqual(res.tracked_size_bytes, 256)
            self.assertIsNotNone(res.ops_per_sec)
            self.assertIsNotNone(res.ns_per_op)
            self.assertIsNotNone(res.custom_metric_stats)
            assert res.custom_metric_stats is not None
            self.assertAlmostEqual(res.custom_metric_stats.mean_ms, 1234.5, places=1)

    def test_strict_interleaving_order(self) -> None:
        cmd = f'"{sys.executable}" -c "pass"'
        opts = RunOptions(runs=4, warmup=1)
        results, order = run_interleaved(
            [("A", cmd, opts), ("B", cmd, opts)],
            runs=4,
            warmup=1,
        )
        self.assertEqual(len(results), 2)
        self.assertEqual(order, ["A", "B", "A", "B", "A", "B", "A", "B"])

    def test_auto_mode_terminates_bounded(self) -> None:
        cmd = f'"{sys.executable}" -c "pass"'
        res = run_benchmark("auto", cmd, RunOptions(runs=5, warmup=1, auto=True, max_runs=8, target_ci_pct=50.0))
        self.assertGreaterEqual(res.stats.count, 5)
        self.assertLessEqual(res.stats.count, 8)

    def test_doctor_flags_debug_env(self) -> None:
        prev = os.environ.get("DEBUG")
        os.environ["DEBUG"] = "1"
        try:
            report = run_doctor()
            self.assertEqual(report["mode"], "doctor")
            debug_check = next(c for c in report["checks"] if c["name"] == "debug_env")
            self.assertEqual(debug_check["status"], "warn")
            self.assertIn("DEBUG", debug_check["value"])
        finally:
            if prev is None:
                os.environ.pop("DEBUG", None)
            else:
                os.environ["DEBUG"] = prev


if __name__ == "__main__":
    unittest.main()
