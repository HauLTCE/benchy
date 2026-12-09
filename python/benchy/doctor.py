"""Environment noise preflight diagnostics (`benchy doctor`)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from benchy.runner import get_environment_info


def _collect_governors() -> list[str]:
    cpu_root = Path("/sys/devices/system/cpu")
    if not cpu_root.is_dir():
        return []
    govs: list[str] = []
    for gov_path in sorted(cpu_root.glob("cpu*/cpufreq/scaling_governor")):
        try:
            text = gov_path.read_text(encoding="utf-8").strip()
            if text:
                govs.append(text)
        except OSError:
            continue
    return govs


def run_doctor() -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    env_info = get_environment_info()
    cpu_count = int(env_info["cpu_count"])

    # 1. Load average (Unix)
    if hasattr(os, "getloadavg"):
        try:
            load1, _load5, _load15 = os.getloadavg()
            ratio = load1 / max(cpu_count, 1)
            status = "ok" if ratio < 0.7 else ("warn" if ratio < 1.2 else "fail")
            checks.append(
                {
                    "name": "cpu_load",
                    "status": status,
                    "value": f"{load1:.2f} / {cpu_count} cores (ratio {ratio:.2f})",
                    "advice": "" if status == "ok" else "Close heavy background processes for lower variance.",
                }
            )
        except OSError:
            pass

    # 2. Linux CPU frequency governors (all CPUs)
    govs = _collect_governors()
    if govs:
        unique_govs = sorted(set(govs))
        all_perf = all(g == "performance" for g in unique_govs)
        status = "ok" if all_perf else "warn"
        checks.append(
            {
                "name": "cpu_governor",
                "status": status,
                "value": ", ".join(unique_govs),
                "advice": "" if all_perf else "Switch all CPUs to 'performance' governor if possible.",
            }
        )

    # 3. Debug environment flags
    debug_flags: list[str] = []
    if os.environ.get("PYTHONDEBUG"):
        debug_flags.append("PYTHONDEBUG")
    if os.environ.get("PYTHONDEVMODE"):
        debug_flags.append("PYTHONDEVMODE")
    if os.environ.get("NODE_ENV") == "development":
        debug_flags.append("NODE_ENV=development")
    if os.environ.get("NODE_OPTIONS"):
        debug_flags.append("NODE_OPTIONS")
    if os.environ.get("DEBUG"):
        debug_flags.append("DEBUG")
    if os.environ.get("RUST_LOG"):
        debug_flags.append("RUST_LOG")
    checks.append(
        {
            "name": "debug_env",
            "status": "warn" if debug_flags else "ok",
            "value": ", ".join(debug_flags) if debug_flags else "clean",
            "advice": "Unset debug env vars to avoid extra logging overhead." if debug_flags else "",
        }
    )

    # 4. CPU core headroom
    checks.append(
        {
            "name": "cpu_cores",
            "status": "ok" if cpu_count >= 2 else "warn",
            "value": str(cpu_count),
            "advice": "" if cpu_count >= 2 else "Single-core runner: increase --runs for tighter intervals.",
        }
    )

    warnings = sum(1 for c in checks if c["status"] == "warn")
    failures = sum(1 for c in checks if c["status"] == "fail")
    readiness = "READY" if failures == 0 and warnings == 0 else ("NOISY" if failures == 0 else "UNSTABLE")

    return {
        "mode": "doctor",
        "readiness": readiness,
        "os": env_info["os"],
        "arch": env_info["arch"],
        "cpu_count": cpu_count,
        "checks": checks,
    }
