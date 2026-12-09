import fs from "node:fs";
import path from "node:path";

const SPARK_BARS = "▁▂▃▄▅▆▇█";
const FORMULA_PREFIX_RE = /^[=+\-@\t\r]/;

export function sparkline(values) {
  const finite = values.filter((v) => typeof v === "number" && Number.isFinite(v));
  if (!finite.length) return "";
  const lo = Math.min(...finite);
  const hi = Math.max(...finite);
  if (hi - lo <= 1e-12) return SPARK_BARS[3].repeat(finite.length);
  return finite
    .map((v) => {
      const idx = Math.max(0, Math.min(7, Math.round(((v - lo) / (hi - lo)) * 7)));
      return SPARK_BARS[idx];
    })
    .join("");
}

export function appendHistory(historyPath, entry) {
  const resolved = path.resolve(historyPath);
  if (fs.existsSync(resolved) && fs.statSync(resolved).isDirectory()) {
    throw new Error(`History path is a directory: ${historyPath}`);
  }
  try {
    fs.mkdirSync(path.dirname(resolved), { recursive: true });
    fs.appendFileSync(
      resolved,
      JSON.stringify({ timestamp: new Date().toISOString(), ...entry }) + "\n",
      "utf8"
    );
    const lines = fs.readFileSync(resolved, "utf8").split(/\r?\n/).filter(Boolean);
    const means = [];
    for (const line of lines) {
      try {
        const obj = JSON.parse(line);
        if (obj.label === entry.label && typeof obj.mean_ms === "number" && Number.isFinite(obj.mean_ms)) {
          means.push(obj.mean_ms);
          if (means.length > 20) means.shift();
        }
      } catch {
        // skip corrupt line
      }
    }
    return means;
  } catch (err) {
    throw new Error(`Failed to update history file '${historyPath}': ${err.message}`);
  }
}

function escapeXml(str) {
  return String(str)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#x27;");
}

function escapeMd(str) {
  return String(str)
    .replaceAll("\\", "\\\\")
    .replaceAll("|", "\\|")
    .replaceAll("`", "\\`")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll("\r", " ")
    .replaceAll("\n", " ");
}

export function renderSvgBadge(label, deltaPct, verdict) {
  const colors = {
    IMPROVEMENT: "#2ea44f",
    PASS: "#0969da",
    INCONCLUSIVE: "#bf8700",
    REGRESSION: "#cf222e",
    FAILED_EXPECTATION: "#cf222e",
    FAIL: "#cf222e",
  };
  const color = colors[verdict] || "#57606a";
  const rawLabel = [...String(label)].slice(0, 28).join("");
  const sign = deltaPct >= 0 ? "+" : "";
  const rawRight = `${sign}${deltaPct.toFixed(1)}% ${verdict}`;
  const safeLabel = escapeXml(rawLabel);
  const safeRight = escapeXml(rawRight);
  const leftW = Math.max(68, [...rawLabel].length * 7 + 16);
  const rightW = Math.max(92, [...rawRight].length * 7 + 16);
  const totalW = leftW + rightW;
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${totalW}" height="20" role="img"><rect width="${leftW}" height="20" rx="3" fill="#24292f"/><rect x="${leftW}" width="${rightW}" height="20" rx="3" fill="${color}"/><g fill="#fff" text-anchor="middle" font-family="Verdana,Geneva,sans-serif" font-size="11"><text x="${(leftW / 2).toFixed(1)}" y="14">${safeLabel}</text><text x="${(leftW + rightW / 2).toFixed(1)}" y="14">${safeRight}</text></g></svg>`;
}

function sanitizeCsvField(val) {
  let clean = String(val).replace(/\r\n|\r|\n/g, " ");
  if (FORMULA_PREFIX_RE.test(clean)) clean = "'" + clean;
  if (clean.includes(",") || clean.includes('"')) {
    return `"${clean.replaceAll('"', '""')}"`;
  }
  return clean;
}

export function exportCsv(samplesByLabel) {
  const lines = ["label,run_index,wall_ms"];
  for (const [label, samples] of Object.entries(samplesByLabel)) {
    const safeLabel = sanitizeCsvField(label);
    for (let i = 0; i < samples.length; i++) {
      lines.push(`${safeLabel},${i},${samples[i].toFixed(4)}`);
    }
  }
  return lines.join("\n") + "\n";
}

export function formatRunTerminal(res, trend = null) {
  const st = res.stats;
  const lines = [
    `benchy run: ${res.label}`,
    `  Command : ${res.command}`,
    `  Samples : ${st.count} (CV: ${st.cv_pct.toFixed(2)}%)`,
    `  Wall    : mean=${st.mean_ms.toFixed(3)}ms  p50=${st.p50_ms.toFixed(3)}ms  p95=${st.p95_ms.toFixed(3)}ms  p99=${st.p99_ms.toFixed(3)}ms`,
    `  Spread  : min=${st.min_ms.toFixed(3)}ms  max=${st.max_ms.toFixed(3)}ms  stddev=${st.stddev_ms.toFixed(3)}ms  MAD=${st.mad_ms.toFixed(3)}ms`,
  ];
  if (res.user_mean_ms !== null && res.sys_mean_ms !== null) {
    lines.push(`  CPU     : user=${res.user_mean_ms.toFixed(3)}ms  sys=${res.sys_mean_ms.toFixed(3)}ms`);
  }
  if (res.peak_rss_kb !== null) {
    lines.push(`  Memory  : peak_rss=${res.peak_rss_kb.toFixed(1)} KB`);
  }
  if (res.ops_per_sec !== null) {
    lines.push(`  Speed   : ${res.ops_per_sec.toFixed(2)} ops/s  (${res.ns_per_op.toFixed(2)} ns/op)`);
  }
  if (res.custom_metric_stats !== null) {
    const cm = res.custom_metric_stats;
    lines.push(`  Metric  : mean=${cm.mean_ms.toFixed(3)}  p50=${cm.p50_ms.toFixed(3)}  p95=${cm.p95_ms.toFixed(3)}`);
  }
  if (res.tracked_size_bytes !== null) {
    lines.push(`  Size    : ${res.tracked_size_bytes} bytes`);
  }
  if (trend && trend.length) {
    lines.push(`  Trend   : ${sparkline(trend)} (${trend.length} runs)`);
  }
  if (res.failed_runs > 0) {
    lines.push(`  Warning : ${res.failed_runs} failed run(s) included in samples (--ignore-failure).`);
  }
  if (st.bimodal) lines.push("  Warning : Bimodal distribution detected (possible GC/JIT or OS jitter).");
  if (st.noisy) lines.push("  Warning : High variance (CV > 15%). Consider increasing --runs or closing background load.");
  if (st.outlier_indices && st.outlier_indices.length) {
    lines.push(`  Outliers: run indices [${st.outlier_indices.join(", ")}]`);
  }
  return lines.join("\n");
}

export function formatRunMarkdown(res, collapsible = false) {
  const st = res.stats;
  const safeLabel = escapeMd(res.label);
  const rows = [
    `| Metric | \`${safeLabel}\` |`,
    `| :--- | ---: |`,
    `| Samples | ${st.count} (CV ${st.cv_pct.toFixed(2)}%) |`,
    `| Mean (ms) | ${st.mean_ms.toFixed(3)} |`,
    `| p50 (ms) | ${st.p50_ms.toFixed(3)} |`,
    `| p95 (ms) | ${st.p95_ms.toFixed(3)} |`,
    `| p99 (ms) | ${st.p99_ms.toFixed(3)} |`,
  ];
  if (res.tracked_size_bytes !== null) {
    rows.push(`| Tracked size (bytes) | ${res.tracked_size_bytes} |`);
  }
  const table = rows.join("\n");
  const header = `**benchy run: \`${safeLabel}\`** (mean ${st.mean_ms.toFixed(3)}ms, p95 ${st.p95_ms.toFixed(3)}ms)`;
  if (!collapsible) return `${header}\n\n${table}`;
  return `<details>\n<summary>${header}</summary>\n\n${table}\n</details>`;
}

export function formatCompareTerminal(payload) {
  const b = payload.baseline;
  const c = payload.candidate;
  const cmp = payload.comparison;
  const mode = payload.mode || "compare";
  const sign = cmp.delta_pct >= 0 ? "+" : "";
  const p50Sign = cmp.p50_delta_pct >= 0 ? "+" : "";
  const lines = [
    `benchy ${mode}: ${b.label} vs ${c.label}`,
    `  Baseline  (${b.label}): mean=${b.stats.mean_ms.toFixed(3)}ms  p50=${b.stats.p50_ms.toFixed(3)}ms  p95=${b.stats.p95_ms.toFixed(3)}ms`,
    `  Candidate (${c.label}): mean=${c.stats.mean_ms.toFixed(3)}ms  p50=${c.stats.p50_ms.toFixed(3)}ms  p95=${c.stats.p95_ms.toFixed(3)}ms`,
    `  Delta     : mean=${sign}${cmp.delta_pct.toFixed(2)}%  p50=${p50Sign}${cmp.p50_delta_pct.toFixed(2)}%  speedup=${cmp.speedup.toFixed(3)}x`,
    `  Stats     : Welch p=${cmp.welch_p.toFixed(6)}  Mann-Whitney p=${cmp.mann_whitney_p.toFixed(6)}  d=${cmp.effect_size_d.toFixed(3)}`,
  ];
  if (cmp.mem_delta_pct !== null && cmp.mem_delta_pct !== undefined) {
    lines.push(`  Memory    : peak RSS delta=${cmp.mem_delta_pct >= 0 ? "+" : ""}${cmp.mem_delta_pct.toFixed(2)}%`);
  }
  if (cmp.size_delta_pct !== null && cmp.size_delta_pct !== undefined) {
    lines.push(`  Size      : artifact delta=${cmp.size_delta_pct >= 0 ? "+" : ""}${cmp.size_delta_pct.toFixed(2)}%`);
  }
  if ((b.failed_runs || 0) > 0 || (c.failed_runs || 0) > 0) {
    lines.push(`  Warning   : failed runs (baseline=${b.failed_runs || 0}, candidate=${c.failed_runs || 0}).`);
  }
  lines.push(`  Verdict   : ${cmp.verdict} — ${cmp.reason}`);
  return lines.join("\n");
}

export function formatCompareMarkdown(payload, collapsible = false) {
  const b = payload.baseline;
  const c = payload.candidate;
  const cmp = payload.comparison;
  const sign = cmp.delta_pct >= 0 ? "+" : "";
  const p50Sign = cmp.p50_delta_pct >= 0 ? "+" : "";
  const rows = [
    `| Metric | Baseline (\`${escapeMd(b.label)}\`) | Candidate (\`${escapeMd(c.label)}\`) | Delta |`,
    `| :--- | ---: | ---: | ---: |`,
    `| Mean (ms) | ${b.stats.mean_ms.toFixed(3)} | ${c.stats.mean_ms.toFixed(3)} | ${sign}${cmp.delta_pct.toFixed(2)}% |`,
    `| p50 (ms) | ${b.stats.p50_ms.toFixed(3)} | ${c.stats.p50_ms.toFixed(3)} | ${p50Sign}${cmp.p50_delta_pct.toFixed(2)}% |`,
    `| p95 (ms) | ${b.stats.p95_ms.toFixed(3)} | ${c.stats.p95_ms.toFixed(3)} | - |`,
    `| Welch p-value | - | - | ${cmp.welch_p.toFixed(6)} |`,
    `| Mann-Whitney p | - | - | ${cmp.mann_whitney_p.toFixed(6)} |`,
    `| Effect size (d) | - | - | ${cmp.effect_size_d.toFixed(3)} |`,
  ];
  if (cmp.mem_delta_pct !== null && cmp.mem_delta_pct !== undefined) {
    rows.push(`| Peak RSS delta | - | - | ${cmp.mem_delta_pct >= 0 ? "+" : ""}${cmp.mem_delta_pct.toFixed(2)}% |`);
  }
  if (cmp.size_delta_pct !== null && cmp.size_delta_pct !== undefined) {
    rows.push(`| Artifact size delta | - | - | ${cmp.size_delta_pct >= 0 ? "+" : ""}${cmp.size_delta_pct.toFixed(2)}% |`);
  }
  const table = rows.join("\n");
  const header = `**benchy verdict: \`${escapeMd(cmp.verdict)}\`** (${sign}${cmp.delta_pct.toFixed(2)}%, ${cmp.speedup.toFixed(2)}x) — ${escapeMd(cmp.reason)}`;
  if (!collapsible) return `${header}\n\n${table}`;
  return `<details>\n<summary>${header}</summary>\n\n${table}\n</details>`;
}

export function formatDiffTerminal(payload) {
  const entries = payload.entries;
  const sorted = [...entries].sort((a, b) => a.stats.mean_ms - b.stats.mean_ms);
  const fastMean = Math.max(sorted[0].stats.mean_ms, 1e-12);
  const lines = ["benchy diff leaderboard:"];
  sorted.forEach((entry, idx) => {
    const rank = idx + 1;
    const ratio = entry.stats.mean_ms / fastMean;
    const tag = rank === 1 ? "fastest" : `${ratio.toFixed(2)}x slower`;
    lines.push(
      `  #${rank} ${entry.label}: mean=${entry.stats.mean_ms.toFixed(3)}ms  p50=${entry.stats.p50_ms.toFixed(3)}ms  p95=${entry.stats.p95_ms.toFixed(3)}ms  (${tag})`
    );
  });
  if (payload.comparison) {
    lines.push(`  Verdict: ${payload.comparison.verdict} — ${payload.comparison.reason}`);
  }
  return lines.join("\n");
}

export function formatDiffMarkdown(payload, collapsible = false) {
  const sorted = [...payload.entries].sort((a, b) => a.stats.mean_ms - b.stats.mean_ms);
  const fastMean = Math.max(sorted[0].stats.mean_ms, 1e-12);
  const rows = [
    "| Rank | Label | Mean (ms) | p50 (ms) | p95 (ms) | Relative |",
    "| ---: | :--- | ---: | ---: | ---: | ---: |",
  ];
  sorted.forEach((entry, idx) => {
    const rank = idx + 1;
    const ratio = entry.stats.mean_ms / fastMean;
    const tag = rank === 1 ? "fastest" : `${ratio.toFixed(2)}x slower`;
    rows.push(
      `| #${rank} | \`${escapeMd(entry.label)}\` | ${entry.stats.mean_ms.toFixed(3)} | ${entry.stats.p50_ms.toFixed(3)} | ${entry.stats.p95_ms.toFixed(3)} | ${tag} |`
    );
  });
  const table = rows.join("\n");
  const cmp = payload.comparison;
  const header = `**benchy diff: \`${escapeMd(cmp.verdict)}\`** — ${escapeMd(cmp.reason)}`;
  if (!collapsible) return `${header}\n\n${table}`;
  return `<details>\n<summary>${header}</summary>\n\n${table}\n</details>`;
}

export function formatDoctorTerminal(payload) {
  const lines = [
    `benchy doctor: ${payload.readiness} (${payload.os} ${payload.arch}, ${payload.cpu_count} cores)`,
  ];
  for (const c of payload.checks) {
    lines.push(`  [${c.status.toUpperCase()}] ${c.name}: ${c.value}${c.advice ? ` — ${c.advice}` : ""}`);
  }
  return lines.join("\n");
}
