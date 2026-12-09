"""Adversarial git worktree isolation, cleanup, and performance bisect tests."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from benchy.git_ops import GitOperationError, bisect_performance, compare_git_refs
from benchy.runner import BenchmarkCommandError, RunOptions


def _git(args: list[str], cwd: Path) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(path: Path) -> None:
    _git(["init", "-b", "main"], path)
    _git(["config", "user.email", "test@benchy.dev"], path)
    _git(["config", "user.name", "benchy test"], path)


class TestGitWorktreesAndBisect(unittest.TestCase):
    def test_dirty_working_tree_untouched_and_zero_leaked_worktrees(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            sub = repo / "pkg"
            sub.mkdir()
            work = sub / "work.py"
            work.write_text("import time; time.sleep(0.002)\n", encoding="utf-8")
            _git(["add", "."], repo)
            _git(["commit", "-m", "fast"], repo)

            _git(["checkout", "-b", "slow"], repo)
            work.write_text("import time; time.sleep(0.020)\n", encoding="utf-8")
            _git(["add", "."], repo)
            _git(["commit", "-m", "slow"], repo)

            # Create uncommitted dirty changes in main workspace
            dirty = repo / "UNCOMMITTED.txt"
            dirty.write_text("do-not-touch", encoding="utf-8")

            res = compare_git_refs(
                sub,  # Run from nested subdirectory
                "main",
                "slow",
                f'"{sys.executable}" work.py',
                RunOptions(runs=5, warmup=1),
                threshold_pct=15.0,
            )
            self.assertEqual(res["comparison"]["verdict"], "REGRESSION")
            self.assertTrue(dirty.exists())
            self.assertEqual(dirty.read_text(encoding="utf-8"), "do-not-touch")

            # Assert zero leaked worktrees
            wt_list = _git(["worktree", "list", "--porcelain"], repo)
            self.assertEqual(wt_list.count("worktree "), 1)

    def test_invalid_ref_and_setup_failure_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            (repo / "a.txt").write_text("hi", encoding="utf-8")
            _git(["add", "."], repo)
            _git(["commit", "-m", "init"], repo)

            with self.assertRaises(GitOperationError):
                compare_git_refs(repo, "main", "nonexistent-ref", "true", RunOptions(runs=2, warmup=0))

            with self.assertRaises(BenchmarkCommandError):
                compare_git_refs(
                    repo,
                    "main",
                    "HEAD",
                    "true",
                    RunOptions(runs=2, warmup=0),
                    setup_cmd=f'"{sys.executable}" -c "import sys; sys.exit(1)"',
                )

            wt_list = _git(["worktree", "list", "--porcelain"], repo)
            self.assertEqual(wt_list.count("worktree "), 1)

    def test_bisect_pinpoints_exact_regressed_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            work = repo / "task.py"

            commits = []
            # 5 commits: 0=fast, 1=fast, 2=SLOW (culprit), 3=slow, 4=slow
            for idx, (sleep_s, msg) in enumerate(
                [
                    (0.002, "c0 fast"),
                    (0.002, "c1 still fast"),
                    (0.025, "c2 introduced slowdown"),
                    (0.025, "c3 docs tweak"),
                    (0.025, "c4 latest"),
                ]
            ):
                work.write_text(f"import time; time.sleep({sleep_s})\n# {idx}\n", encoding="utf-8")
                _git(["add", "task.py"], repo)
                _git(["commit", "-m", msg], repo)
                commits.append(_git(["rev-parse", "HEAD"], repo))

            res = bisect_performance(
                repo,
                commits[0],
                commits[4],
                f'"{sys.executable}" task.py',
                RunOptions(runs=5, warmup=1),
                threshold_pct=20.0,
            )
            self.assertEqual(res["first_bad_commit"], commits[2])
            self.assertEqual(res["first_bad_subject"], "c2 introduced slowdown")

            wt_list = _git(["worktree", "list", "--porcelain"], repo)
            self.assertEqual(wt_list.count("worktree "), 1)


if __name__ == "__main__":
    unittest.main()
