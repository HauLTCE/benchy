"""Isolated git worktree management, commit comparison, and performance bisect."""

from __future__ import annotations

import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from benchy.runner import BenchmarkCommandError, RunOptions, _run_shell, run_interleaved
from benchy.stats import compare_samples


class GitOperationError(RuntimeError):
    """Raised on invalid git repos, unknown refs, or worktree setup errors (exit 2)."""


def _git(args: list[str], cwd: str | Path) -> str:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise GitOperationError("git executable not found in PATH.") from exc
    if proc.returncode != 0:
        msg = proc.stderr.strip() or proc.stdout.strip() or f"git {' '.join(args)} failed"
        raise GitOperationError(msg)
    return proc.stdout.strip()


def resolve_repo_root(cwd: str | Path) -> Path:
    return Path(_git(["rev-parse", "--show-toplevel"], cwd))


def resolve_ref(repo_root: Path, ref: str) -> str:
    return _git(["rev-parse", "--verify", f"{ref}^{{commit}}"], repo_root)


def _has_git_ancestor(cwd: str | Path) -> bool:
    cur = Path(cwd).resolve()
    for parent in (cur, *cur.parents):
        if (parent / ".git").exists():
            return True
    return False


def get_current_sha(cwd: str | Path) -> str | None:
    if not _has_git_ancestor(cwd):
        return None
    try:
        return _git(["rev-parse", "--short", "HEAD"], cwd)
    except GitOperationError:
        return None


def _is_ancestor(repo_root: Path, ancestor_sha: str, descendant_sha: str) -> bool:
    try:
        proc = subprocess.run(
            ["git", "merge-base", "--is-ancestor", ancestor_sha, descendant_sha],
            cwd=str(repo_root),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except FileNotFoundError as exc:
        raise GitOperationError("git executable not found in PATH.") from exc
    return proc.returncode == 0


def list_commits_between(repo_root: Path, good_sha: str, bad_sha: str) -> list[str]:
    """Return chronological first-parent list [good_sha, ..., bad_sha]."""
    if not _is_ancestor(repo_root, good_sha, bad_sha):
        raise GitOperationError(
            f"Ref '{good_sha[:10]}' is not an ancestor of '{bad_sha[:10]}'."
        )
    out = _git(["rev-list", "--first-parent", "--reverse", f"{good_sha}..{bad_sha}"], repo_root)
    middle = [line.strip() for line in out.splitlines() if line.strip()]
    if not middle:
        out2 = _git(["rev-list", "--reverse", "--ancestry-path", f"{good_sha}..{bad_sha}"], repo_root)
        middle = [line.strip() for line in out2.splitlines() if line.strip()]
    return [good_sha, *middle]


@contextmanager
def temporary_worktrees(repo_root: Path, refs: list[str]) -> Iterator[list[tuple[str, str, Path]]]:
    """Create detached git worktrees for each ref and guarantee removal on exit/signal."""
    shas = [resolve_ref(repo_root, ref) for ref in refs]
    base_tmp = Path(tempfile.mkdtemp(prefix="benchy-wt-"))
    created: list[Path] = []
    cleaned = False

    def _cleanup() -> None:
        nonlocal cleaned
        if cleaned:
            return
        cleaned = True
        for wt_path in reversed(created):
            try:
                subprocess.run(
                    ["git", "worktree", "remove", "--force", str(wt_path)],
                    cwd=str(repo_root),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
            except FileNotFoundError:
                pass
        shutil.rmtree(base_tmp, ignore_errors=True)

    prev_sigint = signal.getsignal(signal.SIGINT)
    prev_sigterm = signal.getsignal(signal.SIGTERM)

    def _handle_sigint(_signum: int, _frame: Any) -> None:
        # Async-signal-safe: defer cleanup to the finally block
        raise KeyboardInterrupt("Interrupted by SIGINT")

    def _handle_sigterm(_signum: int, _frame: Any) -> None:
        # Async-signal-safe: defer cleanup to the finally block with exit code 143
        raise SystemExit(143)

    try:
        signal.signal(signal.SIGINT, _handle_sigint)
        signal.signal(signal.SIGTERM, _handle_sigterm)
    except ValueError:
        prev_sigint = None
        prev_sigterm = None

    try:
        items: list[tuple[str, str, Path]] = []
        warned_submodules = False
        for idx, (ref, sha) in enumerate(zip(refs, shas, strict=True)):
            wt_dir = base_tmp / f"wt_{idx}_{sha[:8]}"
            _git(["worktree", "add", "--detach", str(wt_dir), sha], repo_root)
            created.append(wt_dir)
            if not warned_submodules and (wt_dir / ".gitmodules").is_file():
                print(
                    "benchy note: .gitmodules detected; submodules are not initialized automatically in temporary worktrees.",
                    file=sys.stderr,
                )
                warned_submodules = True
            items.append((ref, sha, wt_dir))
        yield items
    finally:
        _cleanup()
        if prev_sigint is not None:
            signal.signal(signal.SIGINT, prev_sigint)
        if prev_sigterm is not None:
            signal.signal(signal.SIGTERM, prev_sigterm)


def _run_setup(setup_cmd: str, cwd: Path, timeout_s: float | None) -> None:
    rc, out_text, *_ = _run_shell(
        setup_cmd,
        cwd=str(cwd),
        timeout_s=timeout_s,
        stdin_bytes=None,
        capture_stdout=False,
        role="Setup command",
    )
    if rc != 0:
        raise BenchmarkCommandError(
            f"Setup command failed in {cwd.name} (exit {rc}): {out_text}", exit_code=1
        )


def _resolve_rel_subdir(repo_dir: str | Path, repo_root: Path) -> Path:
    try:
        return Path(repo_dir).resolve().relative_to(repo_root.resolve())
    except ValueError:
        return Path(".")


def _resolve_worktree_run_dir(wt_path: Path, rel_subdir: Path, ref: str) -> Path:
    run_dir = wt_path / rel_subdir if str(rel_subdir) != "." else wt_path
    if not run_dir.is_dir():
        raise GitOperationError(
            f"Subdirectory '{rel_subdir}' does not exist in ref '{ref}'."
        )
    return run_dir


def _compare_pair_dirs(
    label_a: str,
    dir_a: Path,
    label_b: str,
    dir_b: Path,
    command: str,
    options: RunOptions,
    *,
    threshold_pct: float,
    alpha: float,
    expect_faster_pct: float | None = None,
    max_mem_increase_pct: float | None = None,
    max_size_increase_pct: float | None = None,
) -> tuple[Any, Any, Any, int]:
    entries = [
        (label_a, command, replace(options, cwd=str(dir_a))),
        (label_b, command, replace(options, cwd=str(dir_b))),
    ]
    results, order = run_interleaved(
        entries,
        runs=options.runs,
        warmup=options.warmup,
        auto=options.auto,
        max_runs=options.max_runs,
        target_ci_pct=options.target_ci_pct,
    )
    base_res, cand_res = results[0], results[1]
    comparison = compare_samples(
        base_res.samples_ms,
        cand_res.samples_ms,
        threshold_pct=threshold_pct,
        alpha=alpha,
        expect_faster_pct=expect_faster_pct,
        baseline_mem_kb=base_res.peak_rss_kb,
        candidate_mem_kb=cand_res.peak_rss_kb,
        max_mem_increase_pct=max_mem_increase_pct,
        baseline_size_bytes=base_res.tracked_size_bytes,
        candidate_size_bytes=cand_res.tracked_size_bytes,
        max_size_increase_pct=max_size_increase_pct,
    )
    return base_res, cand_res, comparison, len(order)


def compare_git_refs(
    repo_dir: str | Path,
    ref_a: str,
    ref_b: str,
    command: str,
    options: RunOptions,
    *,
    setup_cmd: str | None = None,
    threshold_pct: float = 5.0,
    alpha: float = 0.05,
    expect_faster_pct: float | None = None,
    max_mem_increase_pct: float | None = None,
    max_size_increase_pct: float | None = None,
) -> dict[str, Any]:
    repo_root = resolve_repo_root(repo_dir)
    rel_subdir = _resolve_rel_subdir(repo_dir, repo_root)

    with temporary_worktrees(repo_root, [ref_a, ref_b]) as worktrees:
        (_, sha_a, wt_a), (_, sha_b, wt_b) = worktrees[0], worktrees[1]
        dir_a = _resolve_worktree_run_dir(wt_a, rel_subdir, ref_a)
        dir_b = _resolve_worktree_run_dir(wt_b, rel_subdir, ref_b)
        if setup_cmd:
            _run_setup(setup_cmd, dir_a, options.timeout_s)
            _run_setup(setup_cmd, dir_b, options.timeout_s)

        base_res, cand_res, comparison, total_samples = _compare_pair_dirs(
            ref_a,
            dir_a,
            ref_b,
            dir_b,
            command,
            options,
            threshold_pct=threshold_pct,
            alpha=alpha,
            expect_faster_pct=expect_faster_pct,
            max_mem_increase_pct=max_mem_increase_pct,
            max_size_increase_pct=max_size_increase_pct,
        )

    return {
        "mode": "compare",
        "command": command,
        "refs": {"baseline": ref_a, "candidate": ref_b},
        "shas": {"baseline": sha_a, "candidate": sha_b},
        "baseline": base_res.to_dict(),
        "candidate": cand_res.to_dict(),
        "comparison": comparison.to_dict(),
        "interleaved_samples": total_samples,
    }


@dataclass
class BisectStep:
    commit: str
    delta_pct: float
    welch_p: float
    verdict: str


def bisect_performance(
    repo_dir: str | Path,
    good_ref: str,
    bad_ref: str,
    command: str,
    options: RunOptions,
    *,
    setup_cmd: str | None = None,
    threshold_pct: float = 5.0,
    alpha: float = 0.05,
    max_mem_increase_pct: float | None = None,
    max_size_increase_pct: float | None = None,
) -> dict[str, Any]:
    """Binary-search commits between good_ref and bad_ref to find first regression."""
    repo_root = resolve_repo_root(repo_dir)
    rel_subdir = _resolve_rel_subdir(repo_dir, repo_root)
    good_sha = resolve_ref(repo_root, good_ref)
    bad_sha = resolve_ref(repo_root, bad_ref)
    commits = list_commits_between(repo_root, good_sha, bad_sha)
    if len(commits) < 2:
        raise GitOperationError(f"Need at least 2 commits between {good_ref} and {bad_ref}.")

    steps: list[BisectStep] = []

    # Keep good_sha worktree alive across all bisect steps (avoid re-creating & re-running setup)
    with temporary_worktrees(repo_root, [good_sha]) as good_wts:
        _, _, good_wt = good_wts[0]
        good_dir = _resolve_worktree_run_dir(good_wt, rel_subdir, good_ref)
        if setup_cmd:
            _run_setup(setup_cmd, good_dir, options.timeout_s)

        def _check_commit(cand_sha: str, run_opts: RunOptions) -> dict[str, Any]:
            with temporary_worktrees(repo_root, [cand_sha]) as cand_wts:
                _, _, cand_wt = cand_wts[0]
                cand_dir = _resolve_worktree_run_dir(cand_wt, rel_subdir, cand_sha[:10])
                if setup_cmd:
                    _run_setup(setup_cmd, cand_dir, run_opts.timeout_s)
                _, _, cmp_obj, _ = _compare_pair_dirs(
                    good_sha[:10],
                    good_dir,
                    cand_sha[:10],
                    cand_dir,
                    command,
                    run_opts,
                    threshold_pct=threshold_pct,
                    alpha=alpha,
                    max_mem_increase_pct=max_mem_increase_pct,
                    max_size_increase_pct=max_size_increase_pct,
                )
                return cmp_obj.to_dict()

        # Verify bad_ref is actually regressed vs. good_ref before bisecting
        initial_cmp = _check_commit(bad_sha, options)
        if initial_cmp["verdict"] != "REGRESSION":
            raise GitOperationError(
                f"No regression verified between {good_ref} and {bad_ref} "
                f"(verdict={initial_cmp['verdict']}, delta={initial_cmp['delta_pct']:+.2f}%)."
            )

        lo = 0
        hi = len(commits) - 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            comp = _check_commit(commits[mid], options)
            if comp["verdict"] == "INCONCLUSIVE":
                retry_opts = replace(options, runs=max(options.runs * 2, options.runs + 4))
                comp = _check_commit(commits[mid], retry_opts)
            verdict = comp["verdict"]
            steps.append(
                BisectStep(
                    commit=commits[mid][:10],
                    delta_pct=float(comp["delta_pct"]),
                    welch_p=float(comp["welch_p"]),
                    verdict=str(verdict),
                )
            )
            if verdict == "INCONCLUSIVE":
                raise GitOperationError(
                    f"Bisect aborted: commit {commits[mid][:10]} remained INCONCLUSIVE after retry "
                    f"(delta={comp['delta_pct']:+.2f}%). Increase --runs or adjust --threshold."
                )
            if verdict == "REGRESSION":
                hi = mid
            else:
                lo = mid

    culprit_sha = commits[hi]
    subject = _git(["log", "-1", "--pretty=%s", culprit_sha], repo_root)
    final_cmp = compare_git_refs(
        repo_dir,
        commits[hi - 1],
        culprit_sha,
        command,
        options,
        setup_cmd=setup_cmd,
        threshold_pct=threshold_pct,
        alpha=alpha,
        max_mem_increase_pct=max_mem_increase_pct,
        max_size_increase_pct=max_size_increase_pct,
    )
    return {
        "mode": "bisect",
        "good_ref": good_ref,
        "bad_ref": bad_ref,
        "commits_scanned": len(commits),
        "steps": [asdict(s) for s in steps],
        "first_bad_commit": culprit_sha,
        "first_bad_short": culprit_sha[:10],
        "first_bad_subject": subject,
        "comparison": final_cmp["comparison"],
    }
