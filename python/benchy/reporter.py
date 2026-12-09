"""Output formatting: terminal tables, JSON, Markdown, PR blocks, CSV, SVG badges, sparklines."""

from __future__ import annotations

import csv
import html
import io
import json
import math
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None  # type: ignore[assignment]

SPARK_BARS = "▁▂▃▄▅▆▇█"
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def sparkline(values: list[float]) -> str:
    finite = [float(v) for v in values if isinstance(v, (int, float)) and math.isfinite(v)]
    if not finite:
        return ""
    lo, hi = min(finite), max(finite)
    if hi - lo <= 1e-12:
        return SPARK_BARS[3] * len(finite)
    out = []
    for v in finite:
        idx = int(round((v - lo) / (hi - lo) * (len(SPARK_BARS) - 1)))
        idx = max(0, min(len(SPARK_BARS) - 1, idx))
        out.append(SPARK_BARS[idx])
    return "".join(out)


def append_history(history_path: Path, entry: dict[str, Any]) -> list[float]:
    if history_path.exists() and history_path.is_dir():
        raise ValueError(f"History path is a directory: {history_path}")
    try:
        history_path.parent.mkdir(parents=True, exist_ok=True)
        record = {"timestamp": datetime.now(UTC).isoformat(), **entry}
        line_out = json.dumps(record) + "\n"
        with history_path.open("a+", encoding="utf-8") as fh:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                fh.write(line_out)
                fh.flush()
                fh.seek(0)
                means: deque[float] = deque(maxlen=20)
                target_label = entry.get("label")
                for line in fh:
                    stripped = line.strip()
                    if not stripped:
                        continue
                    try:
                        obj = json.loads(stripped)
                        if obj.get("label") == target_label and "mean_ms" in obj:
                            val = float(obj["mean_ms"])
                            if math.isfinite(val):
                                means.append(val)
                    except (ValueError, TypeError):
                        continue
            finally:
                if fcntl is not None:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError as exc:
        raise ValueError(f"Failed to update history file '{history_path}': {exc}") from exc
    return list(means)


def _escape_xml(text: str) -> str:
    return html.escape(text, quote=True).replace("'", "&#x27;")


def _escape_md(text: str) -> str:
    return (
        str(text)
        .replace("\\", "\\\\")
        .replace("|", "\\|")
        .replace("`", "\\`")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("\r", " ")
        .replace("\n", " ")
    )


def render_svg_badge(label: str, delta_pct: float, verdict: str) -> str:
    color_map = {
        "IMPROVEMENT": "#2ea44f",
        "PASS": "#0969da",
        "INCONCLUSIVE": "#bf8700",
        "REGRESSION": "#cf222e",
        "FAILED_EXPECTATION": "#cf222e",
        "FAIL": "#cf222e",
    }
    color = color_map.get(verdict, "#57606a")
    raw_label = str(label)[:28]
    raw_right = f"{delta_pct:+.1f}% {verdict}"
    safe_label = _escape_xml(raw_label)
    safe_right = _escape_xml(raw_right)
    left_w = max(68, len(raw_label) * 7 + 16)
    right_w = max(92, len(raw_right) * 7 + 16)
    total_w = left_w + right_w
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{total_w}" height="20" role="img">'
        f'<rect width="{left_w}" height="20" rx="3" fill="#24292f"/>'
        f'<rect x="{left_w}" width="{right_w}" height="20" rx="3" fill="{color}"/>'
        f'<g fill="#fff" text-anchor="middle" font-family="Verdana,Geneva,sans-serif" font-size="11">'
        f'<text x="{left_w / 2:.1f}" y="14">{safe_label}</text>'
        f'<text x="{left_w + right_w / 2:.1f}" y="14">{safe_right}</text>'
        f"</g></svg>"
    )


def _sanitize_csv_label(label: str) -> str:
    clean = str(label).replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    if clean.startswith(_FORMULA_PREFIXES):
        clean = "'" + clean
    return clean


def export_csv(samples_by_label: dict[str, list[float]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerow(["label", "run_index", "wall_ms"])
    for label, samples in samples_by_label.items():
        safe_label = _sanitize_csv_label(label)
        for idx, val in enumerate(samples):
            writer.writerow([safe_label, idx, f"{val:.4f}"])
    return buf.getvalue()


def format_run_terminal(result: dict[str, Any], trend: list[float] | None = None) -> str:
    st = result["stats"]
    lines = [
        f"benchy run: {result['label']}",
        f"  Command : {result['command']}",
        f"  Samples : {st['count']} (CV: {st['cv_pct']:.2f}%)",
        f"  Wall    : mean={st['mean_ms']:.3f}ms  p50={st['p50_ms']:.3f}ms  p95={st['p95_ms']:.3f}ms  p99={st['p99_ms']:.3f}ms",
        f"  Spread  : min={st['min_ms']:.3f}ms  max={st['max_ms']:.3f}ms  stddev={st['stddev_ms']:.3f}ms  MAD={st['mad_ms']:.3f}ms",
    ]
    if result.get("user_mean_ms") is not None and result.get("sys_mean_ms") is not None:
        lines.append(
            f"  CPU     : user={result['user_mean_ms']:.3f}ms  sys={result['sys_mean_ms']:.3f}ms"
        )
    if result.get("peak_rss_kb") is not None:
        lines.append(f"  Memory  : peak_rss={result['peak_rss_kb']:.1f} KB")
    if result.get("ops_per_sec") is not None:
        lines.append(
            f"  Speed   : {result['ops_per_sec']:,.2f} ops/s  ({result['ns_per_op']:,.2f} ns/op)"
        )
    if result.get("custom_metric_stats") is not None:
        cm = result["custom_metric_stats"]
        lines.append(f"  Metric  : mean={cm['mean_ms']:.3f}  p50={cm['p50_ms']:.3f}  p95={cm['p95_ms']:.3f}")
    if result.get("tracked_size_bytes") is not None:
        lines.append(f"  Size    : {result['tracked_size_bytes']:,} bytes")
    if trend:
        lines.append(f"  Trend   : {sparkline(trend)} ({len(trend)} runs)")
    if result.get("failed_runs", 0) > 0:
        lines.append(
            f"  Warning : {result['failed_runs']} failed run(s) included in samples (--ignore-failure)."
        )
    if st.get("bimodal"):
        lines.append("  Warning : Bimodal distribution detected (possible GC/JIT or OS jitter).")
    if st.get("noisy"):
        lines.append("  Warning : High variance (CV > 15%). Consider increasing --runs or closing background load.")
    if st.get("outlier_indices"):
        lines.append(f"  Outliers: run indices {st['outlier_indices']}")
    return "\n".join(lines)


def format_run_markdown(result: dict[str, Any], collapsible: bool = False) -> str:
    st = result["stats"]
    safe_label = _escape_md(result["label"])
    rows = [
        f"| Metric | `{safe_label}` |",
        "| :--- | ---: |",
        f"| Samples | {st['count']} (CV {st['cv_pct']:.2f}%) |",
        f"| Mean (ms) | {st['mean_ms']:.3f} |",
        f"| p50 (ms) | {st['p50_ms']:.3f} |",
        f"| p95 (ms) | {st['p95_ms']:.3f} |",
        f"| p99 (ms) | {st['p99_ms']:.3f} |",
    ]
    if result.get("peak_rss_kb") is not None:
        rows.append(f"| Peak RSS (KB) | {result['peak_rss_kb']:.1f} |")
    if result.get("tracked_size_bytes") is not None:
        rows.append(f"| Tracked size (bytes) | {result['tracked_size_bytes']} |")
    table = "\n".join(rows)
    header = f"**benchy run: `{safe_label}`** (mean {st['mean_ms']:.3f}ms, p95 {st['p95_ms']:.3f}ms)"
    if not collapsible:
        return f"{header}\n\n{table}"
    return f"<details>\n<summary>{header}</summary>\n\n{table}\n</details>"


def format_compare_terminal(payload: dict[str, Any]) -> str:
    base = payload["baseline"]
    cand = payload["candidate"]
    cmp = payload["comparison"]
    mode = payload.get("mode", "compare")
    lines = [
        f"benchy {mode}: {base['label']} vs {cand['label']}",
        f"  Baseline  ({base['label']}): mean={base['stats']['mean_ms']:.3f}ms  p50={base['stats']['p50_ms']:.3f}ms  p95={base['stats']['p95_ms']:.3f}ms",
        f"  Candidate ({cand['label']}): mean={cand['stats']['mean_ms']:.3f}ms  p50={cand['stats']['p50_ms']:.3f}ms  p95={cand['stats']['p95_ms']:.3f}ms",
        f"  Delta     : mean={cmp['delta_pct']:+.2f}%  p50={cmp['p50_delta_pct']:+.2f}%  speedup={cmp['speedup']:.3f}x",
        f"  Stats     : Welch p={cmp['welch_p']:.6f}  Mann-Whitney p={cmp['mann_whitney_p']:.6f}  d={cmp['effect_size_d']:.3f}",
    ]
    if cmp.get("mem_delta_pct") is not None:
        lines.append(f"  Memory    : peak RSS delta={cmp['mem_delta_pct']:+.2f}%")
    if cmp.get("size_delta_pct") is not None:
        lines.append(f"  Size      : artifact delta={cmp['size_delta_pct']:+.2f}%")
    if base.get("failed_runs", 0) > 0 or cand.get("failed_runs", 0) > 0:
        lines.append(
            f"  Warning   : failed runs (baseline={base.get('failed_runs', 0)}, candidate={cand.get('failed_runs', 0)})."
        )
    lines.append(f"  Verdict   : {cmp['verdict']} — {cmp['reason']}")
    return "\n".join(lines)


def format_compare_markdown(payload: dict[str, Any], collapsible: bool = False) -> str:
    base = payload["baseline"]
    cand = payload["candidate"]
    cmp = payload["comparison"]
    base_label = _escape_md(base["label"])
    cand_label = _escape_md(cand["label"])
    rows = [
        f"| Metric | Baseline (`{base_label}`) | Candidate (`{cand_label}`) | Delta |",
        "| :--- | ---: | ---: | ---: |",
        f"| Mean (ms) | {base['stats']['mean_ms']:.3f} | {cand['stats']['mean_ms']:.3f} | {cmp['delta_pct']:+.2f}% |",
        f"| p50 (ms) | {base['stats']['p50_ms']:.3f} | {cand['stats']['p50_ms']:.3f} | {cmp['p50_delta_pct']:+.2f}% |",
        f"| p95 (ms) | {base['stats']['p95_ms']:.3f} | {cand['stats']['p95_ms']:.3f} | - |",
        f"| Welch p-value | - | - | {cmp['welch_p']:.6f} |",
        f"| Mann-Whitney p | - | - | {cmp['mann_whitney_p']:.6f} |",
        f"| Effect size (d) | - | - | {cmp['effect_size_d']:.3f} |",
    ]
    if cmp.get("mem_delta_pct") is not None:
        rows.append(f"| Peak RSS delta | - | - | {cmp['mem_delta_pct']:+.2f}% |")
    if cmp.get("size_delta_pct") is not None:
        rows.append(f"| Artifact size delta | - | - | {cmp['size_delta_pct']:+.2f}% |")
    table = "\n".join(rows)
    safe_reason = _escape_md(cmp["reason"])
    header = (
        f"**benchy verdict: `{_escape_md(cmp['verdict'])}`** "
        f"({cmp['delta_pct']:+.2f}%, {cmp['speedup']:.2f}x) — {safe_reason}"
    )
    if not collapsible:
        return f"{header}\n\n{table}"
    return f"<details>\n<summary>{header}</summary>\n\n{table}\n</details>"


def format_diff_terminal(payload: dict[str, Any]) -> str:
    entries = payload["entries"]
    fastest = min(entries, key=lambda e: e["stats"]["mean_ms"])
    fast_mean = max(fastest["stats"]["mean_ms"], 1e-12)
    lines = ["benchy diff leaderboard:"]
    for rank, entry in enumerate(sorted(entries, key=lambda e: e["stats"]["mean_ms"]), start=1):
        ratio = entry["stats"]["mean_ms"] / fast_mean
        tag = "fastest" if rank == 1 else f"{ratio:.2f}x slower"
        lines.append(
            f"  #{rank} {entry['label']}: mean={entry['stats']['mean_ms']:.3f}ms  "
            f"p50={entry['stats']['p50_ms']:.3f}ms  p95={entry['stats']['p95_ms']:.3f}ms  ({tag})"
        )
    cmp = payload.get("comparison")
    if cmp:
        lines.append(f"  Verdict: {cmp['verdict']} — {cmp['reason']}")
    return "\n".join(lines)


def format_diff_markdown(payload: dict[str, Any], collapsible: bool = False) -> str:
    entries = payload["entries"]
    fastest = min(entries, key=lambda e: e["stats"]["mean_ms"])
    fast_mean = max(fastest["stats"]["mean_ms"], 1e-12)
    rows = [
        "| Rank | Label | Mean (ms) | p50 (ms) | p95 (ms) | Relative |",
        "| ---: | :--- | ---: | ---: | ---: | ---: |",
    ]
    for rank, entry in enumerate(sorted(entries, key=lambda e: e["stats"]["mean_ms"]), start=1):
        ratio = entry["stats"]["mean_ms"] / fast_mean
        tag = "fastest" if rank == 1 else f"{ratio:.2f}x slower"
        rows.append(
            f"| #{rank} | `{_escape_md(entry['label'])}` | {entry['stats']['mean_ms']:.3f} | "
            f"{entry['stats']['p50_ms']:.3f} | {entry['stats']['p95_ms']:.3f} | {tag} |"
        )
    table = "\n".join(rows)
    cmp = payload["comparison"]
    header = f"**benchy diff: `{_escape_md(cmp['verdict'])}`** — {_escape_md(cmp['reason'])}"
    if not collapsible:
        return f"{header}\n\n{table}"
    return f"<details>\n<summary>{header}</summary>\n\n{table}\n</details>"


def format_doctor_terminal(payload: dict[str, Any]) -> str:
    lines = [
        f"benchy doctor: {payload['readiness']} ({payload['os']} {payload['arch']}, {payload['cpu_count']} cores)"
    ]
    for chk in payload["checks"]:
        line = f"  [{chk['status'].upper()}] {chk['name']}: {chk['value']}"
        if chk.get("advice"):
            line += f" — {chk['advice']}"
        lines.append(line)
    return "\n".join(lines)
