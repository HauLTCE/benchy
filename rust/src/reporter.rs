//! Zero-dependency JSON, terminal, Markdown, PR, CSV, history, sparkline, and SVG badge formatting.

use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::Path;
use std::time::{SystemTime, UNIX_EPOCH};

use crate::doctor::{DoctorReport, EnvInfo};
use crate::git_ops::{BisectPayload, ComparePayload};
use crate::runner::BenchmarkResult;
use crate::stats::{ComparisonResult, SummaryStats};

pub fn escape_json(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 2);
    out.push('"');
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

pub fn fmt_f64(v: f64) -> String {
    if !v.is_finite() {
        "null".to_string()
    } else if v == 0.0 {
        "0".to_string()
    } else {
        format!("{}", v)
    }
}

fn fmt_opt_f64(v: Option<f64>) -> String {
    match v {
        Some(x) => fmt_f64(x),
        None => "null".to_string(),
    }
}

fn fmt_opt_u64(v: Option<u64>) -> String {
    match v {
        Some(x) => format!("{}", x),
        None => "null".to_string(),
    }
}

fn fmt_opt_str(v: Option<&str>) -> String {
    match v {
        Some(s) => escape_json(s),
        None => "null".to_string(),
    }
}

pub fn env_to_json(e: &EnvInfo) -> String {
    format!(
        "{{\"os\":{},\"arch\":{},\"cpu_count\":{},\"runtime\":{}}}",
        escape_json(&e.os),
        escape_json(&e.arch),
        e.cpu_count,
        escape_json(&e.runtime)
    )
}

pub fn stats_to_json(st: &SummaryStats) -> String {
    let outliers: Vec<String> = st.outlier_indices.iter().map(|i| i.to_string()).collect();
    format!(
        "{{\"count\":{},\"min_ms\":{},\"max_ms\":{},\"mean_ms\":{},\"stddev_ms\":{},\"p50_ms\":{},\"p95_ms\":{},\"p99_ms\":{},\"mad_ms\":{},\"cv_pct\":{},\"outlier_indices\":[{}],\"bimodal\":{},\"noisy\":{}}}",
        st.count,
        fmt_f64(st.min_ms),
        fmt_f64(st.max_ms),
        fmt_f64(st.mean_ms),
        fmt_f64(st.stddev_ms),
        fmt_f64(st.p50_ms),
        fmt_f64(st.p95_ms),
        fmt_f64(st.p99_ms),
        fmt_f64(st.mad_ms),
        fmt_f64(st.cv_pct),
        outliers.join(","),
        st.bimodal,
        st.noisy
    )
}

pub fn result_to_json(
    res: &BenchmarkResult,
    mode: Option<&str>,
    git_sha: Option<&str>,
    param_value: Option<&str>,
) -> String {
    let samples: Vec<String> = res.samples_ms.iter().map(|&x| fmt_f64(x)).collect();
    let mode_field = match mode {
        Some(m) => format!("\"mode\":{},", escape_json(m)),
        None => String::new(),
    };
    let sha_field = if mode.is_some() {
        format!(",\"git_sha\":{}", fmt_opt_str(git_sha))
    } else {
        String::new()
    };
    let param_field = match param_value {
        Some(pv) => format!(",\"param_value\":{}", escape_json(pv)),
        None => String::new(),
    };
    let custom_stats = match &res.custom_metric_stats {
        Some(s) => stats_to_json(s),
        None => "null".to_string(),
    };
    format!(
        "{{{}\"label\":{},\"command\":{},\"stats\":{},\"samples_ms\":[{}],\"user_mean_ms\":{},\"sys_mean_ms\":{},\"peak_rss_kb\":{},\"ops_per_sec\":{},\"ns_per_op\":{},\"custom_metric_stats\":{},\"tracked_size_bytes\":{},\"failed_runs\":{},\"environment\":{}{}{}}}",
        mode_field,
        escape_json(&res.label),
        escape_json(&res.command),
        stats_to_json(&res.stats),
        samples.join(","),
        fmt_opt_f64(res.user_mean_ms),
        fmt_opt_f64(res.sys_mean_ms),
        fmt_opt_f64(res.peak_rss_kb),
        fmt_opt_f64(res.ops_per_sec),
        fmt_opt_f64(res.ns_per_op),
        custom_stats,
        fmt_opt_u64(res.tracked_size_bytes),
        res.failed_runs,
        env_to_json(&res.environment),
        sha_field,
        param_field
    )
}

pub fn comparison_to_json(cmp: &ComparisonResult) -> String {
    format!(
        "{{\"baseline_mean_ms\":{},\"candidate_mean_ms\":{},\"baseline_p50_ms\":{},\"candidate_p50_ms\":{},\"delta_pct\":{},\"p50_delta_pct\":{},\"speedup\":{},\"welch_t\":{},\"welch_p\":{},\"mann_whitney_u\":{},\"mann_whitney_p\":{},\"effect_size_d\":{},\"significant\":{},\"verdict\":{},\"reason\":{},\"mem_delta_pct\":{},\"size_delta_pct\":{}}}",
        fmt_f64(cmp.baseline_mean_ms),
        fmt_f64(cmp.candidate_mean_ms),
        fmt_f64(cmp.baseline_p50_ms),
        fmt_f64(cmp.candidate_p50_ms),
        fmt_f64(cmp.delta_pct),
        fmt_f64(cmp.p50_delta_pct),
        fmt_f64(cmp.speedup),
        fmt_f64(cmp.welch_t),
        fmt_f64(cmp.welch_p),
        fmt_f64(cmp.mann_whitney_u),
        fmt_f64(cmp.mann_whitney_p),
        fmt_f64(cmp.effect_size_d),
        cmp.significant,
        escape_json(&cmp.verdict),
        escape_json(&cmp.reason),
        fmt_opt_f64(cmp.mem_delta_pct),
        fmt_opt_f64(cmp.size_delta_pct)
    )
}

pub fn compare_to_json(p: &ComparePayload) -> String {
    format!(
        "{{\"mode\":{},\"command\":{},\"refs\":{{\"baseline\":{},\"candidate\":{}}},\"shas\":{{\"baseline\":{},\"candidate\":{}}},\"baseline\":{},\"candidate\":{},\"comparison\":{},\"interleaved_samples\":{}}}",
        escape_json(&p.mode),
        escape_json(&p.command),
        escape_json(&p.ref_a),
        escape_json(&p.ref_b),
        escape_json(&p.sha_a),
        escape_json(&p.sha_b),
        result_to_json(&p.baseline, None, None, None),
        result_to_json(&p.candidate, None, None, None),
        comparison_to_json(&p.comparison),
        p.interleaved_samples
    )
}

pub fn bisect_to_json(p: &BisectPayload) -> String {
    let steps: Vec<String> = p
        .steps
        .iter()
        .map(|s| {
            format!(
                "{{\"step\":{},\"commit\":{},\"short\":{},\"subject\":{},\"verdict\":{},\"delta_pct\":{}}}",
                s.step,
                escape_json(&s.commit),
                escape_json(&s.short),
                escape_json(&s.subject),
                escape_json(&s.verdict),
                fmt_f64(s.delta_pct)
            )
        })
        .collect();
    format!(
        "{{\"mode\":\"bisect\",\"good_ref\":{},\"bad_ref\":{},\"commits_scanned\":{},\"steps_count\":{},\"steps\":[{}],\"first_bad_commit\":{},\"first_bad_short\":{},\"first_bad_subject\":{},\"comparison\":{}}}",
        escape_json(&p.good_ref),
        escape_json(&p.bad_ref),
        p.commits_scanned,
        p.steps_count,
        steps.join(","),
        escape_json(&p.first_bad_commit),
        escape_json(&p.first_bad_short),
        escape_json(&p.first_bad_subject),
        comparison_to_json(&p.comparison)
    )
}

pub fn doctor_to_json(d: &DoctorReport) -> String {
    let checks: Vec<String> = d
        .checks
        .iter()
        .map(|c| {
            format!(
                "{{\"name\":{},\"status\":{},\"value\":{},\"advice\":{}}}",
                escape_json(&c.name),
                escape_json(&c.status),
                escape_json(&c.value),
                escape_json(&c.advice)
            )
        })
        .collect();
    format!(
        "{{\"mode\":\"doctor\",\"readiness\":{},\"os\":{},\"arch\":{},\"cpu_count\":{},\"checks\":[{}]}}",
        escape_json(&d.readiness),
        escape_json(&d.os),
        escape_json(&d.arch),
        d.cpu_count,
        checks.join(",")
    )
}

pub fn format_doctor_terminal(d: &DoctorReport) -> String {
    let mut lines = vec![format!(
        "benchy doctor: {} ({} {}, {} cores)",
        d.readiness, d.os, d.arch, d.cpu_count
    )];
    for c in &d.checks {
        if c.advice.is_empty() {
            lines.push(format!(
                "  [{}] {}: {}",
                c.status.to_uppercase(),
                c.name,
                c.value
            ));
        } else {
            lines.push(format!(
                "  [{}] {}: {} — {}",
                c.status.to_uppercase(),
                c.name,
                c.value,
                c.advice
            ));
        }
    }
    lines.join("\n")
}

pub fn format_run_terminal(res: &BenchmarkResult) -> String {
    let st = &res.stats;
    let mut lines = vec![
        format!("benchy run: {}", res.label),
        format!("  Command : {}", res.command),
        format!("  Samples : {} (CV: {:.2}%)", st.count, st.cv_pct),
        format!(
            "  Wall    : mean={:.3}ms  p50={:.3}ms  p95={:.3}ms  p99={:.3}ms",
            st.mean_ms, st.p50_ms, st.p95_ms, st.p99_ms
        ),
        format!(
            "  Spread  : min={:.3}ms  max={:.3}ms  stddev={:.3}ms  MAD={:.3}ms",
            st.min_ms, st.max_ms, st.stddev_ms, st.mad_ms
        ),
    ];
    if let (Some(ops), Some(ns)) = (res.ops_per_sec, res.ns_per_op) {
        lines.push(format!("  Speed   : {:.2} ops/s  ({:.2} ns/op)", ops, ns));
    }
    if let Some(m) = &res.custom_metric_stats {
        lines.push(format!(
            "  Metric  : mean={:.4}  p50={:.4}  min={:.4}  max={:.4}",
            m.mean_ms, m.p50_ms, m.min_ms, m.max_ms
        ));
    }
    if let Some(sz) = res.tracked_size_bytes {
        lines.push(format!("  Size    : {} bytes", sz));
    }
    if !st.outlier_indices.is_empty() {
        let idx_str: Vec<String> = st.outlier_indices.iter().map(|i| i.to_string()).collect();
        lines.push(format!(
            "  Outliers: {} sample(s) at index [{}]",
            st.outlier_indices.len(),
            idx_str.join(", ")
        ));
    }
    if res.failed_runs > 0 {
        lines.push(format!(
            "  Failed  : {} run(s) exited non-zero",
            res.failed_runs
        ));
    }
    if st.bimodal {
        lines.push("  Warning : Bimodal distribution detected.".to_string());
    }
    if st.noisy {
        lines.push("  Warning : High variance (CV > 15%).".to_string());
    }
    lines.join("\n")
}

fn escape_md(s: &str) -> String {
    s.replace('\\', "\\\\")
        .replace('|', "\\|")
        .replace('`', "\\`")
        .replace('\n', " ")
        .replace('\r', "")
}

pub fn format_run_markdown(res: &BenchmarkResult) -> String {
    let st = &res.stats;
    let mut rows = vec![
        format!("**benchy run: `{}`**", escape_md(&res.label)),
        String::new(),
        "| Metric | Value |".to_string(),
        "| :--- | ---: |".to_string(),
        format!("| Mean (ms) | {:.3} |", st.mean_ms),
        format!("| p50 (ms) | {:.3} |", st.p50_ms),
        format!("| p95 (ms) | {:.3} |", st.p95_ms),
        format!("| p99 (ms) | {:.3} |", st.p99_ms),
        format!("| Stddev (ms) | {:.3} |", st.stddev_ms),
        format!("| CV (%) | {:.2}% |", st.cv_pct),
    ];
    if let (Some(ops), Some(ns)) = (res.ops_per_sec, res.ns_per_op) {
        rows.push(format!(
            "| Throughput | {:.2} ops/s ({:.2} ns/op) |",
            ops, ns
        ));
    }
    if let Some(sz) = res.tracked_size_bytes {
        rows.push(format!("| Tracked Size | {} bytes |", sz));
    }
    rows.join("\n")
}

pub fn format_compare_terminal(p: &ComparePayload) -> String {
    let b = &p.baseline;
    let c = &p.candidate;
    let cmp = &p.comparison;
    let mut lines = vec![
        format!("benchy {}: {} vs {}", p.mode, b.label, c.label),
        format!(
            "  Baseline  ({}): mean={:.3}ms  p50={:.3}ms  p95={:.3}ms",
            b.label, b.stats.mean_ms, b.stats.p50_ms, b.stats.p95_ms
        ),
        format!(
            "  Candidate ({}): mean={:.3}ms  p50={:.3}ms  p95={:.3}ms",
            c.label, c.stats.mean_ms, c.stats.p50_ms, c.stats.p95_ms
        ),
        format!(
            "  Delta     : mean={:+.2}%  p50={:+.2}%  speedup={:.3}x",
            cmp.delta_pct, cmp.p50_delta_pct, cmp.speedup
        ),
        format!(
            "  Stats     : Welch p={:.6}  Mann-Whitney p={:.6}  d={:.3}",
            cmp.welch_p, cmp.mann_whitney_p, cmp.effect_size_d
        ),
    ];
    if let Some(md) = cmp.mem_delta_pct {
        lines.push(format!("  Memory    : {:+.2}%", md));
    }
    if let Some(sd) = cmp.size_delta_pct {
        lines.push(format!("  Size      : {:+.2}%", sd));
    }
    lines.push(format!("  Verdict   : {} — {}", cmp.verdict, cmp.reason));
    lines.join("\n")
}

pub fn format_compare_markdown(p: &ComparePayload, collapsible: bool) -> String {
    let b = &p.baseline;
    let c = &p.candidate;
    let cmp = &p.comparison;
    let mut rows = vec![
        format!(
            "| Metric | Baseline (`{}`) | Candidate (`{}`) | Delta |",
            escape_md(&b.label),
            escape_md(&c.label)
        ),
        "| :--- | ---: | ---: | ---: |".to_string(),
        format!(
            "| Mean (ms) | {:.3} | {:.3} | {:+.2}% |",
            b.stats.mean_ms, c.stats.mean_ms, cmp.delta_pct
        ),
        format!(
            "| p50 (ms) | {:.3} | {:.3} | {:+.2}% |",
            b.stats.p50_ms, c.stats.p50_ms, cmp.p50_delta_pct
        ),
        format!(
            "| p95 (ms) | {:.3} | {:.3} | - |",
            b.stats.p95_ms, c.stats.p95_ms
        ),
        format!("| Welch p-value | - | - | {:.6} |", cmp.welch_p),
        format!("| Mann-Whitney p | - | - | {:.6} |", cmp.mann_whitney_p),
        format!("| Effect size (d) | - | - | {:.3} |", cmp.effect_size_d),
    ];
    if let Some(md) = cmp.mem_delta_pct {
        rows.push(format!("| Peak RSS Delta | - | - | {:+.2}% |", md));
    }
    if let Some(sd) = cmp.size_delta_pct {
        rows.push(format!("| Tracked Size Delta | - | - | {:+.2}% |", sd));
    }
    let table = rows.join("\n");
    let header = format!(
        "**benchy verdict: `{}`** ({:+.2}%, {:.2}x) — {}",
        cmp.verdict, cmp.delta_pct, cmp.speedup, cmp.reason
    );
    if collapsible {
        format!(
            "<details>\n<summary>{}</summary>\n\n{}\n</details>",
            header, table
        )
    } else {
        format!("{}\n\n{}", header, table)
    }
}

pub fn format_diff_terminal(
    results: &[BenchmarkResult],
    comparisons: &[(String, ComparisonResult)],
) -> String {
    let mut lines = vec!["benchy diff:".to_string()];
    for r in results {
        lines.push(format!(
            "  {}: mean={:.3}ms  p50={:.3}ms  p95={:.3}ms  (CV: {:.2}%)",
            r.label, r.stats.mean_ms, r.stats.p50_ms, r.stats.p95_ms, r.stats.cv_pct
        ));
    }
    for (pair, cmp) in comparisons {
        lines.push(format!(
            "  {} -> {} ({:+.2}%, {:.3}x) — {}",
            pair, cmp.verdict, cmp.delta_pct, cmp.speedup, cmp.reason
        ));
    }
    lines.join("\n")
}

pub fn format_diff_markdown(
    results: &[BenchmarkResult],
    comparisons: &[(String, ComparisonResult)],
    collapsible: bool,
) -> String {
    let mut rows = vec![
        "| Label | Mean (ms) | p50 (ms) | p95 (ms) | CV (%) |".to_string(),
        "| :--- | ---: | ---: | ---: | ---: |".to_string(),
    ];
    for r in results {
        rows.push(format!(
            "| `{}` | {:.3} | {:.3} | {:.3} | {:.2}% |",
            escape_md(&r.label),
            r.stats.mean_ms,
            r.stats.p50_ms,
            r.stats.p95_ms,
            r.stats.cv_pct
        ));
    }
    let primary = &comparisons[0].1;
    let header = format!(
        "**benchy diff: `{}`** ({:+.2}%, {:.2}x) — {}",
        primary.verdict, primary.delta_pct, primary.speedup, primary.reason
    );
    let body = rows.join("\n");
    if collapsible {
        format!(
            "<details>\n<summary>{}</summary>\n\n{}\n</details>",
            header, body
        )
    } else {
        format!("{}\n\n{}", header, body)
    }
}

fn escape_xml(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for ch in s.chars() {
        match ch {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            '\'' => out.push_str("&#39;"),
            c => out.push(c),
        }
    }
    out
}

pub fn render_svg_badge(label: &str, delta_pct: f64, verdict: &str) -> String {
    let color = match verdict {
        "IMPROVEMENT" => "#2ea44f",
        "PASS" => "#0969da",
        "INCONCLUSIVE" => "#bf8700",
        "REGRESSION" | "FAILED_EXPECTATION" => "#cf222e",
        _ => "#57606a",
    };
    let clean_label: String = if label.chars().count() > 28 {
        let mut s: String = label.chars().take(27).collect();
        s.push('…');
        s
    } else {
        label.to_string()
    };
    let safe_delta = if delta_pct.is_finite() {
        delta_pct
    } else {
        0.0
    };
    let right_text = format!("{:+.1}% {}", safe_delta, verdict);
    let left_w = (clean_label.chars().count() * 7 + 16).max(68);
    let right_w = (right_text.chars().count() * 7 + 16).max(92);
    let total_w = left_w + right_w;
    format!(
        "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"{}\" height=\"20\" role=\"img\"><rect width=\"{}\" height=\"20\" rx=\"3\" fill=\"#24292f\"/><rect x=\"{}\" width=\"{}\" height=\"20\" rx=\"3\" fill=\"{}\"/><g fill=\"#fff\" text-anchor=\"middle\" font-family=\"Verdana,Geneva,sans-serif\" font-size=\"11\"><text x=\"{:.1}\" y=\"14\">{}</text><text x=\"{:.1}\" y=\"14\">{}</text></g></svg>",
        total_w,
        left_w,
        left_w,
        right_w,
        color,
        (left_w as f64) / 2.0,
        escape_xml(&clean_label),
        (left_w as f64) + (right_w as f64) / 2.0,
        escape_xml(&right_text)
    )
}

fn sanitize_csv_cell(s: &str) -> String {
    let safe = match s.chars().next() {
        Some('=') | Some('+') | Some('-') | Some('@') | Some('\t') | Some('\r') => {
            format!("'{}", s)
        }
        _ => s.to_string(),
    };
    format!("\"{}\"", safe.replace('"', "\"\""))
}

pub fn export_csv(entries: &[(&str, &[f64])]) -> String {
    let mut out = String::from("label,run_index,wall_ms\n");
    for (label, samples) in entries {
        let cell = sanitize_csv_cell(label);
        for (i, v) in samples.iter().enumerate() {
            let safe_v = if v.is_finite() { *v } else { 0.0 };
            out.push_str(&format!("{},{},{:.4}\n", cell, i, safe_v));
        }
    }
    out
}

#[allow(dead_code)]
pub fn sparkline(values: &[f64]) -> String {
    let blocks = ['▁', '▂', '▃', '▄', '▅', '▆', '▇', '█'];
    let finite: Vec<f64> = values.iter().copied().filter(|v| v.is_finite()).collect();
    if finite.is_empty() {
        return String::new();
    }
    let lo = finite.iter().copied().fold(f64::INFINITY, f64::min);
    let hi = finite.iter().copied().fold(f64::NEG_INFINITY, f64::max);
    let span = hi - lo;
    if span <= 1e-12 {
        return std::iter::repeat(blocks[3]).take(finite.len()).collect();
    }
    finite
        .iter()
        .map(|&v| {
            let idx = (((v - lo) / span) * ((blocks.len() - 1) as f64)).round() as usize;
            blocks[idx.min(blocks.len() - 1)]
        })
        .collect()
}

pub fn append_history(
    path: &Path,
    res: &BenchmarkResult,
    git_sha: Option<&str>,
) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        if !parent.as_os_str().is_empty() {
            fs::create_dir_all(parent).map_err(|e| format!("History dir error: {}", e))?;
        }
    }
    let ts = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    let line = format!(
        "{{\"timestamp\":{},\"label\":{},\"git_sha\":{},\"mean_ms\":{},\"p50_ms\":{},\"p95_ms\":{},\"cv_pct\":{}}}\n",
        ts,
        escape_json(&res.label),
        fmt_opt_str(git_sha),
        fmt_f64(res.stats.mean_ms),
        fmt_f64(res.stats.p50_ms),
        fmt_f64(res.stats.p95_ms),
        fmt_f64(res.stats.cv_pct)
    );
    let mut f = OpenOptions::new()
        .create(true)
        .append(true)
        .open(path)
        .map_err(|e| format!("Failed to open history file '{}': {}", path.display(), e))?;
    f.write_all(line.as_bytes())
        .map_err(|e| format!("Failed to write history file '{}': {}", path.display(), e))
}
