"""Self-contained local demo showing a fast commit vs. a regressed commit."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from benchy.git_ops import GitOperationError, compare_git_refs
from benchy.runner import RunOptions


def _git(args: list[str], cwd: Path) -> None:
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


def run_demo(runs: int = 8, warmup: int = 1) -> dict[str, Any]:
    if runs < 1:
        raise ValueError("--runs must be >= 1.")
    if warmup < 0:
        raise ValueError("--warmup must be >= 0.")
    tmp = Path(tempfile.mkdtemp(prefix="benchy-demo-"))
    try:
        _git(["init"], tmp)
        _git(["checkout", "-B", "main"], tmp)
        _git(["config", "user.email", "demo@benchy.dev"], tmp)
        _git(["config", "user.name", "benchy demo"], tmp)
        _git(["config", "commit.gpgsign", "false"], tmp)

        script = tmp / "work.py"
        script.write_text(
            "import time\ntime.sleep(0.005)\nprint('ok')\n",
            encoding="utf-8",
        )
        _git(["add", "work.py"], tmp)
        _git(["commit", "--no-gpg-sign", "-m", "fast baseline implementation"], tmp)

        _git(["checkout", "-b", "regressed"], tmp)
        script.write_text(
            "import time\ntime.sleep(0.060)\nprint('ok')\n",
            encoding="utf-8",
        )
        _git(["add", "work.py"], tmp)
        _git(["commit", "--no-gpg-sign", "-m", "accidental slowdown"], tmp)

        cmd = f'"{sys.executable}" work.py'
        res = compare_git_refs(
            tmp,
            "main",
            "regressed",
            cmd,
            RunOptions(runs=runs, warmup=warmup),
            threshold_pct=10.0,
            alpha=0.05,
        )
        res["mode"] = "demo"
        return res
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
