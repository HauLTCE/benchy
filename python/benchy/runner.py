"""Subprocess benchmark runner for benchy.

Supports nanosecond wall timing, true per-child user/sys CPU & peak RSS via
os.wait4 (Unix), process-group timeout cleanup, --prepare hooks, --stdin
injection, --ops throughput, --metric-regex extraction, --track-size, and
--auto Student's t confidence-interval stopping.

Note: commands are executed via the platform shell (`sh -c` / `cmd /C`), which
adds a small constant shell-startup overhead to every timing sample.
"""

from __future__ import annotations

import math
import os
import platform
import re
import signal
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from benchy.stats import SummaryStats, mean, round_half_away, sample_variance, summarize

_STDERR_SNIPPET_LIMIT = 2000

# Two-tailed Student's t critical values t_{0.975, df} for 95% confidence intervals
_T_CRIT_95: dict[int, float] = {
    1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571,
    6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228,
    11: 2.201, 12: 2.179, 13: 2.160, 14: 2.145, 15: 2.131,
    16: 2.120, 17: 2.110, 18: 2.101, 19: 2.093, 20: 2.086,
    21: 2.080, 22: 2.074, 23: 2.069, 24: 2.064, 25: 2.060,
    26: 2.056, 27: 2.052, 28: 2.048, 29: 2.045, 30: 2.042,
}


def _t_critical_95(df: int) -> float:
    if df <= 0:
        return 12.706
    if df in _T_CRIT_95:
        return _T_CRIT_95[df]
    if df <= 60:
        return 2.042 - (df - 30) * (2.042 - 2.000) / 30.0
    if df <= 120:
        return 2.000 - (df - 60) * (2.000 - 1.980) / 60.0
    return 1.960


class BenchmarkCommandError(RuntimeError):
    """Raised when a benchmarked command exits non-zero or times out."""

    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.exit_code = exit_code


@dataclass
class SampleRecord:
    index: int
    wall_ms: float
    user_ms: float | None = None
    sys_ms: float | None = None
    max_rss_kb: float | None = None
    exit_code: int = 0
    custom_metric: float | None = None
    tracked_size_bytes: int | None = None


@dataclass
class RunOptions:
    runs: int = 10
    warmup: int = 2
    timeout_s: float | None = None
    cwd: str | None = None
    prepare: str | None = None
    stdin_bytes: bytes | None = None
    ignore_failure: bool = False
    ops: int | None = None
    metric_regex: str | None = None
    track_size: str | None = None
    auto: bool = False
    max_runs: int = 40
    target_ci_pct: float = 3.0


@dataclass
class BenchmarkResult:
    label: str
    command: str
    stats: SummaryStats
    samples_ms: list[float]
    user_mean_ms: float | None = None
    sys_mean_ms: float | None = None
    peak_rss_kb: float | None = None
    ops_per_sec: float | None = None
    ns_per_op: float | None = None
    custom_metric_stats: SummaryStats | None = None
    tracked_size_bytes: int | None = None
    failed_runs: int = 0
    environment: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["stats"] = self.stats.to_dict()
        if self.custom_metric_stats is not None:
            data["custom_metric_stats"] = self.custom_metric_stats.to_dict()
        return data


def normalize_os(raw: str) -> str:
    low = raw.lower()
    if low in ("darwin", "macos"):
        return "macos"
    if low in ("windows", "win32"):
        return "windows"
    if low == "linux":
        return "linux"
    return low


def normalize_arch(raw: str) -> str:
    low = raw.lower()
    if low in ("amd64", "x64", "x86_64"):
        return "x86_64"
    if low in ("arm64", "aarch64"):
        return "aarch64"
    return low


def get_environment_info() -> dict[str, Any]:
    return {
        "os": normalize_os(platform.system()),
        "arch": normalize_arch(platform.machine()),
        "cpu_count": os.cpu_count() or 1,
        "runtime": f"python-{platform.python_version()}",
    }


def _decode_status(raw_status: int) -> int:
    if os.WIFEXITED(raw_status):
        return os.WEXITSTATUS(raw_status)
    if os.WIFSIGNALED(raw_status):
        return 128 + os.WTERMSIG(raw_status)
    return 1


def _run_shell_posix(
    command: str,
    *,
    cwd: str | None,
    timeout_s: float | None,
    stdin_bytes: bytes | None,
    capture_stdout: bool,
    role: str = "Command",
) -> tuple[int, str, float, float | None, float | None, float | None]:
    t0 = time.perf_counter_ns()
    proc = subprocess.Popen(
        command,
        shell=True,
        cwd=cwd,
        stdin=subprocess.PIPE if stdin_bytes is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE if capture_stdout else subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )

    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []

    def _drain(stream: Any, bucket: list[bytes]) -> None:
        try:
            while True:
                chunk = stream.read(8192)
                if not chunk:
                    break
                bucket.append(chunk)
        finally:
            stream.close()

    def _feed_stdin(stream: Any, payload: bytes) -> None:
        try:
            stream.write(payload)
            stream.flush()
        except BrokenPipeError:
            pass
        finally:
            try:
                stream.close()
            except OSError:
                pass

    threads: list[threading.Thread] = []
    if stdin_bytes is not None and proc.stdin is not None:
        t_in = threading.Thread(target=_feed_stdin, args=(proc.stdin, stdin_bytes), daemon=True)
        t_in.start()
        threads.append(t_in)
    if capture_stdout and proc.stdout is not None:
        t_out = threading.Thread(target=_drain, args=(proc.stdout, out_chunks), daemon=True)
        t_out.start()
        threads.append(t_out)
    if proc.stderr is not None:
        t_err = threading.Thread(target=_drain, args=(proc.stderr, err_chunks), daemon=True)
        t_err.start()
        threads.append(t_err)

    wait_result: list[tuple[int, Any]] = []
    wait_err: list[BaseException] = []

    def _waiter() -> None:
        try:
            _pid, status, rusage = os.wait4(proc.pid, 0)
            wait_result.append((status, rusage))
        except BaseException as exc:  # pragma: no cover - defensive
            wait_err.append(exc)

    wait_thread = threading.Thread(target=_waiter, daemon=True)
    wait_thread.start()
    wait_thread.join(timeout=timeout_s)

    if wait_thread.is_alive():
        # Kill entire process group so grandchild processes never leak
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except OSError:
            proc.kill()
        wait_thread.join(timeout=2.0)
        for th in threads:
            th.join(timeout=1.0)
        proc.returncode = -signal.SIGKILL
        raise BenchmarkCommandError(
            f"{role} timed out after {timeout_s}s: {command}", exit_code=1
        )

    elapsed_ms = (time.perf_counter_ns() - t0) / 1_000_000.0
    for th in threads:
        th.join(timeout=2.0)

    if wait_err:
        raise BenchmarkCommandError(f"Wait failed for {command}: {wait_err[0]}", exit_code=1)

    raw_status, rusage = wait_result[0]
    rc = _decode_status(raw_status)
    proc.returncode = rc

    user_ms = max(0.0, float(rusage.ru_utime) * 1000.0)
    sys_ms = max(0.0, float(rusage.ru_stime) * 1000.0)
    rss_kb = (
        float(rusage.ru_maxrss) / 1024.0
        if sys.platform == "darwin"
        else float(rusage.ru_maxrss)
    )

    stdout_text = b"".join(out_chunks).decode("utf-8", errors="replace") if capture_stdout else ""
    if rc != 0:
        err_snip = b"".join(err_chunks).decode("utf-8", errors="replace").strip()[:_STDERR_SNIPPET_LIMIT]
        return rc, err_snip or stdout_text, elapsed_ms, user_ms, sys_ms, rss_kb
    return rc, stdout_text, elapsed_ms, user_ms, sys_ms, rss_kb


def _run_shell(
    command: str,
    *,
    cwd: str | None,
    timeout_s: float | None,
    stdin_bytes: bytes | None,
    capture_stdout: bool,
    role: str = "Command",
) -> tuple[int, str, float, float | None, float | None, float | None]:
    if timeout_s is not None and (not math.isfinite(timeout_s) or timeout_s <= 0.0):
        raise ValueError("--timeout must be a positive finite number > 0.")

    if os.name == "posix" and hasattr(os, "wait4"):
        return _run_shell_posix(
            command,
            cwd=cwd,
            timeout_s=timeout_s,
            stdin_bytes=stdin_bytes,
            capture_stdout=capture_stdout,
            role=role,
        )

    # Windows fallback
    t0 = time.perf_counter_ns()
    creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    proc = subprocess.Popen(
        command,
        shell=True,
        cwd=cwd,
        stdin=subprocess.PIPE if stdin_bytes is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE if capture_stdout else subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        creationflags=creationflags,
    )
    try:
        out_b, err_b = proc.communicate(input=stdin_bytes, timeout=timeout_s)
    except subprocess.TimeoutExpired as exc:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        proc.kill()
        proc.communicate()
        raise BenchmarkCommandError(
            f"{role} timed out after {timeout_s}s: {command}", exit_code=1
        ) from exc
    elapsed_ms = (time.perf_counter_ns() - t0) / 1_000_000.0
    stdout_text = out_b.decode("utf-8", errors="replace") if (capture_stdout and out_b) else ""
    if proc.returncode != 0:
        err_snip = (err_b or b"").decode("utf-8", errors="replace").strip()[:_STDERR_SNIPPET_LIMIT]
        return proc.returncode, err_snip or stdout_text, elapsed_ms, None, None, None
    return proc.returncode, stdout_text, elapsed_ms, None, None, None


def _compile_metric_regex(pattern: str | None) -> re.Pattern[str] | None:
    if pattern is None:
        return None
    try:
        return re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"Invalid --metric-regex '{pattern}': {exc}") from exc


def execute_single_sample(
    command: str,
    index: int,
    options: RunOptions,
    compiled_metric_re: re.Pattern[str] | None = None,
    *,
    warned_missing_size: list[bool] | None = None,
) -> SampleRecord:
    if options.prepare:
        prep_rc, prep_out, *_ = _run_shell(
            options.prepare,
            cwd=options.cwd,
            timeout_s=options.timeout_s,
            stdin_bytes=None,
            capture_stdout=False,
            role="Prepare command",
        )
        if prep_rc != 0:
            raise BenchmarkCommandError(
                f"Prepare command failed (exit {prep_rc}): {prep_out}", exit_code=1
            )

    rc, out_text, wall_ms, user_ms, sys_ms, rss_kb = _run_shell(
        command,
        cwd=options.cwd,
        timeout_s=options.timeout_s,
        stdin_bytes=options.stdin_bytes,
        capture_stdout=compiled_metric_re is not None,
        role="Command",
    )
    if rc != 0 and not options.ignore_failure:
        raise BenchmarkCommandError(
            f"Command exited with status {rc}: {out_text or command}", exit_code=1
        )

    custom_val: float | None = None
    if compiled_metric_re is not None and rc == 0:
        match = compiled_metric_re.search(out_text)
        if match:
            raw_num = (match.group(1) if match.lastindex else match.group(0)).strip()
            if raw_num:
                try:
                    parsed = float(raw_num)
                    if math.isfinite(parsed):
                        custom_val = parsed
                except ValueError:
                    custom_val = None

    size_bytes: int | None = None
    if options.track_size:
        target = Path(options.track_size)
        if not target.is_absolute() and options.cwd:
            target = Path(options.cwd) / target
        try:
            st = target.stat()
            if target.is_file():
                size_bytes = st.st_size
            elif warned_missing_size is not None and not warned_missing_size[0]:
                print(
                    f"benchy warning: --track-size path is not a regular file: {target}",
                    file=sys.stderr,
                )
                warned_missing_size[0] = True
        except OSError:
            if warned_missing_size is not None and not warned_missing_size[0]:
                print(
                    f"benchy warning: --track-size file not found: {target}",
                    file=sys.stderr,
                )
                warned_missing_size[0] = True

    return SampleRecord(
        index=index,
        wall_ms=wall_ms,
        user_ms=user_ms,
        sys_ms=sys_ms,
        max_rss_kb=rss_kb,
        exit_code=rc,
        custom_metric=custom_val,
        tracked_size_bytes=size_bytes,
    )


def _relative_ci_halfwidth_pct(samples: list[float]) -> float:
    n = len(samples)
    if n < 5:
        return 100.0
    avg = mean(samples)
    if avg <= 1e-12:
        return 0.0
    sd = math.sqrt(sample_variance(samples, avg))
    t_crit = _t_critical_95(n - 1)
    half = t_crit * (sd / math.sqrt(n))
    return (half / avg) * 100.0


def build_benchmark_result(
    label: str,
    command: str,
    records: list[SampleRecord],
    options: RunOptions,
) -> BenchmarkResult:
    wall_samples = [r.wall_ms for r in records]
    raw_mean = mean(wall_samples)
    stats = summarize(wall_samples)
    user_vals = [r.user_ms for r in records if r.user_ms is not None]
    sys_vals = [r.sys_ms for r in records if r.sys_ms is not None]
    rss_vals = [r.max_rss_kb for r in records if r.max_rss_kb is not None]
    metric_vals = [r.custom_metric for r in records if r.custom_metric is not None]
    size_vals = [r.tracked_size_bytes for r in records if r.tracked_size_bytes is not None]
    failed = sum(1 for r in records if r.exit_code != 0)

    if options.metric_regex and not metric_vals and records:
        print(
            f"benchy warning: --metric-regex '{options.metric_regex}' matched 0 of {len(records)} runs.",
            file=sys.stderr,
        )

    ops_per_sec: float | None = None
    ns_per_op: float | None = None
    if options.ops and options.ops > 0 and raw_mean > 1e-12:
        ops_per_sec = round_half_away(options.ops / (raw_mean / 1000.0), 2)
        ns_per_op = round_half_away((raw_mean * 1_000_000.0) / options.ops, 2)

    return BenchmarkResult(
        label=label,
        command=command,
        stats=stats,
        samples_ms=[round_half_away(x, 4) for x in wall_samples],
        user_mean_ms=round_half_away(mean(user_vals), 4) if user_vals else None,
        sys_mean_ms=round_half_away(mean(sys_vals), 4) if sys_vals else None,
        peak_rss_kb=round_half_away(max(rss_vals), 2) if rss_vals else None,
        ops_per_sec=ops_per_sec,
        ns_per_op=ns_per_op,
        custom_metric_stats=summarize(metric_vals) if metric_vals else None,
        tracked_size_bytes=size_vals[-1] if size_vals else None,
        failed_runs=failed,
        environment=get_environment_info(),
    )


def run_benchmark(label: str, command: str, options: RunOptions) -> BenchmarkResult:
    if options.runs < 1:
        raise ValueError("--runs must be >= 1.")
    if options.warmup < 0:
        raise ValueError("--warmup must be >= 0.")
    compiled_re = _compile_metric_regex(options.metric_regex)
    warned_missing_size = [False]

    # Do not capture stdout or run regex matching during warmup runs
    for i in range(options.warmup):
        execute_single_sample(command, -(options.warmup - i), options, None)

    records: list[SampleRecord] = []
    target_runs = options.runs
    max_runs = max(target_runs, options.max_runs) if options.auto else target_runs

    for i in range(max_runs):
        records.append(
            execute_single_sample(
                command,
                i,
                options,
                compiled_re,
                warned_missing_size=warned_missing_size,
            )
        )
        if (
            options.auto
            and len(records) >= max(5, target_runs)
            and _relative_ci_halfwidth_pct([r.wall_ms for r in records]) <= options.target_ci_pct
        ):
            break

    return build_benchmark_result(label, command, records, options)


def run_interleaved(
    entries: list[tuple[str, str, RunOptions]],
    *,
    runs: int,
    warmup: int,
    auto: bool = False,
    max_runs: int = 40,
    target_ci_pct: float = 3.0,
) -> tuple[list[BenchmarkResult], list[str]]:
    """Run multiple commands in strict interleaved order (A, B, A, B...) to cancel drift."""
    if runs < 1:
        raise ValueError("--runs must be >= 1.")
    if warmup < 0:
        raise ValueError("--warmup must be >= 0.")
    compiled = [_compile_metric_regex(opts.metric_regex) for _, _, opts in entries]
    warned_flags = [[False] for _ in entries]

    for w in range(warmup):
        for _idx, (_label, cmd, opts) in enumerate(entries):
            execute_single_sample(cmd, -(warmup - w), opts, None)

    per_entry: list[list[SampleRecord]] = [[] for _ in entries]
    execution_order: list[str] = []
    target = runs
    limit = max(target, max_runs) if auto else target

    for i in range(limit):
        for idx, (label, cmd, opts) in enumerate(entries):
            rec = execute_single_sample(
                cmd,
                i,
                opts,
                compiled[idx],
                warned_missing_size=warned_flags[idx],
            )
            per_entry[idx].append(rec)
            execution_order.append(label)
        if auto and (i + 1) >= max(5, target):
            all_stable = all(
                _relative_ci_halfwidth_pct([r.wall_ms for r in recs]) <= target_ci_pct
                for recs in per_entry
            )
            if all_stable:
                break

    results = [
        build_benchmark_result(label, cmd, per_entry[idx], opts)
        for idx, (label, cmd, opts) in enumerate(entries)
    ]
    return results, execution_order
