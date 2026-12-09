//! benchy (Rust) — Zero-dependency micro-benchmark & statistical CI regression gate.

mod doctor;
mod git_ops;
mod json;
mod reporter;
mod runner;
mod stats;

use std::collections::HashMap;
use std::env;
use std::fs;
use std::path::Path;
use std::process;
use std::thread;
use std::time::Duration;

use doctor::{environment_info, run_doctor};
use git_ops::{bisect_performance, compare_git_refs, current_git_sha, run_demo, ComparePayload};
use json::parse_json;
use reporter::{
    append_history, bisect_to_json, compare_to_json, comparison_to_json, doctor_to_json,
    escape_json, export_csv, fmt_f64, format_compare_markdown, format_compare_terminal,
    format_diff_markdown, format_diff_terminal, format_doctor_terminal, format_run_markdown,
    format_run_terminal, render_svg_badge, result_to_json,
};
use runner::{run_benchmark, run_interleaved, BenchmarkResult, RunOptions};
use stats::{compare_samples, estimate_complexity, summarize, GateConfig};

const VERSION: &str = "1.0.0";

struct ParsedArgs {
    flags: HashMap<String, String>,
    bools: Vec<String>,
    cmd_list: Vec<String>,
    positional: Vec<String>,
}

const KNOWN_BOOL_FLAGS: &[&str] = &[
    "json",
    "ignore-failure",
    "auto",
    "strict",
    "help",
    "version",
];

const KNOWN_VALUE_FLAGS: &[&str] = &[
    "cmd",
    "runs",
    "warmup",
    "timeout",
    "prepare",
    "stdin",
    "ops",
    "metric-regex",
    "track-size",
    "max-runs",
    "target-ci",
    "threshold",
    "alpha",
    "expect-faster",
    "max-mem-increase",
    "max-size-increase",
    "format",
    "label",
    "param",
    "export-csv",
    "badge",
    "save-baseline",
    "history",
    "repo",
    "setup",
    "baseline",
    "config",
];

fn parse_args(args: &[String]) -> Result<ParsedArgs, String> {
    let mut flags = HashMap::new();
    let mut bools = Vec::new();
    let mut cmd_list = Vec::new();
    let mut positional = Vec::new();
    let mut i = 0;
    let mut end_of_opts = false;

    while i < args.len() {
        let a = &args[i];
        if end_of_opts {
            positional.push(a.clone());
            i += 1;
            continue;
        }
        if a == "--" {
            end_of_opts = true;
            i += 1;
            continue;
        }
        if a == "-h" {
            bools.push("--help".to_string());
            i += 1;
            continue;
        }
        if let Some(rest) = a.strip_prefix("--") {
            let (key, inline_val) = match rest.find('=') {
                Some(eq) => (&rest[..eq], Some(rest[eq + 1..].to_string())),
                None => (rest, None),
            };
            if KNOWN_BOOL_FLAGS.contains(&key) {
                if inline_val.is_some() {
                    return Err(format!("Flag --{} does not take a value", key));
                }
                bools.push(format!("--{}", key));
            } else if KNOWN_VALUE_FLAGS.contains(&key) {
                let val = match inline_val {
                    Some(v) => v,
                    None => {
                        if i + 1 >= args.len() {
                            return Err(format!("Missing value for --{}", key));
                        }
                        i += 1;
                        args[i].clone()
                    }
                };
                if key == "cmd" {
                    cmd_list.push(val.clone());
                }
                flags.insert(key.to_string(), val);
            } else {
                return Err(format!("Unknown flag '--{}'", key));
            }
        } else if a.starts_with('-') && a.len() > 1 {
            return Err(format!("Unknown flag '{}'", a));
        } else {
            positional.push(a.clone());
        }
        i += 1;
    }

    Ok(ParsedArgs {
        flags,
        bools,
        cmd_list,
        positional,
    })
}

fn has_bool(p: &ParsedArgs, name: &str) -> bool {
    p.bools.iter().any(|b| b == name)
}

fn parse_usize_flag(
    p: &ParsedArgs,
    name: &str,
    default: usize,
    min: usize,
) -> Result<usize, String> {
    match p.flags.get(name) {
        None => Ok(default),
        Some(raw) => {
            let v: usize = raw
                .parse()
                .map_err(|_| format!("Invalid integer for --{}: '{}'", name, raw))?;
            if v < min {
                return Err(format!("--{} must be >= {}", name, min));
            }
            Ok(v)
        }
    }
}

fn parse_u64_opt_flag(p: &ParsedArgs, name: &str, min: u64) -> Result<Option<u64>, String> {
    match p.flags.get(name) {
        None => Ok(None),
        Some(raw) => {
            let v: u64 = raw
                .parse()
                .map_err(|_| format!("Invalid integer for --{}: '{}'", name, raw))?;
            if v < min {
                return Err(format!("--{} must be >= {}", name, min));
            }
            Ok(Some(v))
        }
    }
}

fn parse_f64_flag(
    p: &ParsedArgs,
    name: &str,
    default: f64,
    min_exclusive: Option<f64>,
    min_inclusive: Option<f64>,
    max_exclusive: Option<f64>,
) -> Result<f64, String> {
    match p.flags.get(name) {
        None => Ok(default),
        Some(raw) => {
            let v: f64 = raw
                .parse()
                .map_err(|_| format!("Invalid number for --{}: '{}'", name, raw))?;
            if !v.is_finite() {
                return Err(format!("--{} must be a finite number", name));
            }
            if let Some(lo) = min_exclusive {
                if v <= lo {
                    return Err(format!("--{} must be > {}", name, lo));
                }
            }
            if let Some(lo) = min_inclusive {
                if v < lo {
                    return Err(format!("--{} must be >= {}", name, lo));
                }
            }
            if let Some(hi) = max_exclusive {
                if v >= hi {
                    return Err(format!("--{} must be < {}", name, hi));
                }
            }
            Ok(v)
        }
    }
}

fn parse_f64_opt_flag(
    p: &ParsedArgs,
    name: &str,
    min_exclusive: Option<f64>,
    min_inclusive: Option<f64>,
) -> Result<Option<f64>, String> {
    match p.flags.get(name) {
        None => Ok(None),
        Some(raw) => {
            let v: f64 = raw
                .parse()
                .map_err(|_| format!("Invalid number for --{}: '{}'", name, raw))?;
            if !v.is_finite() {
                return Err(format!("--{} must be a finite number", name));
            }
            if let Some(lo) = min_exclusive {
                if v <= lo {
                    return Err(format!("--{} must be > {}", name, lo));
                }
            }
            if let Some(lo) = min_inclusive {
                if v < lo {
                    return Err(format!("--{} must be >= {}", name, lo));
                }
            }
            Ok(Some(v))
        }
    }
}

fn validate_format(p: &ParsedArgs, allowed: &[&str]) -> Result<String, String> {
    let fmt = p
        .flags
        .get("format")
        .map(|s| s.as_str())
        .unwrap_or("terminal");
    if !allowed.contains(&fmt) {
        return Err(format!(
            "Invalid --format '{}'. Allowed: {}",
            fmt,
            allowed.join(", ")
        ));
    }
    Ok(fmt.to_string())
}

fn build_opts(
    p: &ParsedArgs,
    default_runs: usize,
    default_warmup: usize,
) -> Result<RunOptions, String> {
    let stdin_bytes = match p.flags.get("stdin") {
        Some(path) => {
            Some(fs::read(path).map_err(|e| format!("Stdin file error '{}': {}", path, e))?)
        }
        None => None,
    };
    let runs = parse_usize_flag(p, "runs", default_runs, 1)?;
    let warmup = parse_usize_flag(p, "warmup", default_warmup, 0)?;
    let timeout_s = parse_f64_opt_flag(p, "timeout", Some(0.0), None)?;
    let ops = parse_u64_opt_flag(p, "ops", 1)?;
    let max_runs = parse_usize_flag(p, "max-runs", 40, 1)?;
    let target_ci_pct = parse_f64_flag(p, "target-ci", 3.0, Some(0.0), None, None)?;

    Ok(RunOptions {
        runs,
        warmup,
        timeout_s,
        cwd: None,
        prepare: p.flags.get("prepare").cloned(),
        stdin_bytes,
        ignore_failure: has_bool(p, "--ignore-failure"),
        ops,
        metric_regex: p.flags.get("metric-regex").cloned(),
        track_size: p.flags.get("track-size").cloned(),
        auto: has_bool(p, "--auto"),
        max_runs,
        target_ci_pct,
    })
}

fn build_gate(p: &ParsedArgs) -> Result<GateConfig, String> {
    let threshold_pct = parse_f64_flag(p, "threshold", 5.0, None, Some(0.0), None)?;
    let alpha = parse_f64_flag(p, "alpha", 0.05, Some(0.0), None, Some(1.0))?;
    let expect_faster_pct = parse_f64_opt_flag(p, "expect-faster", Some(0.0), None)?;
    let max_mem_increase_pct = parse_f64_opt_flag(p, "max-mem-increase", None, Some(0.0))?;
    let max_size_increase_pct = parse_f64_opt_flag(p, "max-size-increase", None, Some(0.0))?;

    Ok(GateConfig {
        threshold_pct,
        alpha,
        expect_faster_pct,
        baseline_mem_kb: None,
        candidate_mem_kb: None,
        max_mem_increase_pct,
        baseline_size_bytes: None,
        candidate_size_bytes: None,
        max_size_increase_pct,
    })
}

fn write_output_file(path: &str, content: &str, kind: &str) -> Result<(), String> {
    let p = Path::new(path);
    if let Some(parent) = p.parent() {
        if !parent.as_os_str().is_empty() {
            fs::create_dir_all(parent).map_err(|e| {
                format!("Failed to create directory for {} '{}': {}", kind, path, e)
            })?;
        }
    }
    fs::write(p, content).map_err(|e| format!("Failed to write {} '{}': {}", kind, path, e))
}

fn is_valid_diff_label(prefix: &str) -> bool {
    let mut chars = prefix.chars();
    let first = match chars.next() {
        Some(c) if c.is_ascii_alphabetic() => c,
        _ => return false,
    };
    let all_valid = chars.all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '.' || c == '-');
    if !all_valid {
        return false;
    }
    // Reject ALL_CAPS env-var assignments like FOO=1 ./app
    let is_all_caps_env = first.is_ascii_uppercase()
        && prefix
            .chars()
            .all(|c| c.is_ascii_uppercase() || c.is_ascii_digit() || c == '_');
    !is_all_caps_env
}

fn parse_diff_cmd(raw: &str, idx: usize) -> (String, String) {
    if let Some(eq) = raw.find('=') {
        let left = &raw[..eq];
        let right = &raw[eq + 1..];
        if !right.is_empty() && is_valid_diff_label(left) {
            return (left.to_string(), right.to_string());
        }
    }
    (format!("cmd{}", idx + 1), raw.to_string())
}

fn has_shell_metachars(s: &str) -> bool {
    s.chars()
        .any(|c| matches!(c, ';' | '|' | '&' | '`' | '$' | '\n' | '\r'))
}

fn print_help(sub: Option<&str>) {
    match sub {
        Some("run") => {
            println!("Usage: benchy run --cmd <command> [options]");
            println!("Options: --runs N --warmup N --label NAME --param K=v1,v2 --timeout S --prepare CMD");
            println!("         --stdin FILE --ops N --metric-regex RE --track-size PATH --auto --max-runs N");
            println!(
                "         --target-ci PCT --ignore-failure --save-baseline FILE --history FILE"
            );
            println!(
                "         --export-csv FILE --badge FILE --format terminal|json|markdown --json"
            );
        }
        Some("compare") => {
            println!("Usage: benchy compare <refA> <refB> --cmd <command> [options]");
            println!(
                "Options: --repo DIR --setup CMD --runs N --warmup N --threshold PCT --alpha A"
            );
            println!("         --expect-faster PCT --max-mem-increase PCT --max-size-increase PCT");
            println!("         --track-size PATH --auto --export-csv FILE --badge FILE --format terminal|json|markdown|pr --json");
        }
        Some("diff") => {
            println!(
                "Usage: benchy diff --cmd [label=]cmd1 --cmd [label=]cmd2 [--cmd ...] [options]"
            );
            println!("Options: --runs N --warmup N --threshold PCT --alpha A --expect-faster PCT");
            println!(
                "         --export-csv FILE --badge FILE --format terminal|json|markdown|pr --json"
            );
        }
        Some("bisect") => {
            println!("Usage: benchy bisect <goodRef> <badRef> --cmd <command> [options]");
            println!(
                "Options: --repo DIR --setup CMD --runs N --warmup N --threshold PCT --alpha A"
            );
            println!(
                "         --max-mem-increase PCT --max-size-increase PCT --track-size PATH --json"
            );
        }
        Some("check") => {
            println!("Usage: benchy check --baseline <file.json> --cmd <command> [options]");
            println!("Options: --runs N --warmup N --threshold PCT --alpha A --expect-faster PCT");
            println!("         --max-mem-increase PCT --max-size-increase PCT --track-size PATH");
            println!(
                "         --export-csv FILE --badge FILE --format terminal|json|markdown|pr --json"
            );
        }
        Some("suite") => {
            println!("Usage: benchy suite [config.json] [--config config.json] [options]");
            println!("Options: --format terminal|json --json");
        }
        Some("doctor") => {
            println!("Usage: benchy doctor [--strict] [--json]");
        }
        Some("demo") => {
            println!("Usage: benchy demo [--runs N] [--warmup N] [--format terminal|json|markdown|pr] [--json]");
        }
        _ => {
            println!("benchy (Rust) — Zero-dependency micro-benchmark & CI regression gate");
            println!("Subcommands: run, compare, diff, bisect, check, suite, doctor, demo");
            println!("Run `benchy <subcommand> --help` for subcommand options.");
        }
    }
}

fn load_baseline_json(path: &str) -> Result<BenchmarkResult, String> {
    let raw = fs::read_to_string(path)
        .map_err(|e| format!("Failed to read baseline '{}': {}", path, e))?;
    let val =
        parse_json(&raw).map_err(|e| format!("Invalid JSON in baseline '{}': {}", path, e))?;
    let samples_arr = val
        .get("samples_ms")
        .and_then(|v| v.as_array())
        .ok_or_else(|| "Baseline JSON missing 'samples_ms' array".to_string())?;
    let mut samples_ms = Vec::with_capacity(samples_arr.len());
    for item in samples_arr {
        let n = item
            .as_f64()
            .ok_or_else(|| "Baseline 'samples_ms' contains non-numeric entry".to_string())?;
        samples_ms.push(n);
    }
    if samples_ms.is_empty() {
        return Err("Baseline 'samples_ms' array is empty".to_string());
    }
    let label = val
        .get("label")
        .and_then(|v| v.as_str())
        .unwrap_or("baseline")
        .to_string();
    let command = val
        .get("command")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let peak_rss_kb = val.get("peak_rss_kb").and_then(|v| v.as_f64());
    let tracked_size_bytes = val.get("tracked_size_bytes").and_then(|v| v.as_u64());
    let ops_per_sec = val.get("ops_per_sec").and_then(|v| v.as_f64());
    let ns_per_op = val.get("ns_per_op").and_then(|v| v.as_f64());
    let failed_runs = val.get("failed_runs").and_then(|v| v.as_u64()).unwrap_or(0) as usize;

    Ok(BenchmarkResult {
        label,
        command,
        stats: summarize(&samples_ms),
        samples_ms,
        user_mean_ms: val.get("user_mean_ms").and_then(|v| v.as_f64()),
        sys_mean_ms: val.get("sys_mean_ms").and_then(|v| v.as_f64()),
        peak_rss_kb,
        ops_per_sec,
        ns_per_op,
        custom_metric_stats: None,
        tracked_size_bytes,
        failed_runs,
        environment: environment_info(),
    })
}

fn run_suite_cmd(config_path: &str, use_json: bool) -> i32 {
    let raw = match fs::read_to_string(config_path) {
        Ok(s) => s,
        Err(e) => {
            eprintln!(
                "benchy error: Failed to read suite config '{}': {}",
                config_path, e
            );
            return 2;
        }
    };
    let val = match parse_json(&raw) {
        Ok(v) => v,
        Err(e) => {
            eprintln!(
                "benchy error: Invalid JSON in suite config '{}': {}",
                config_path, e
            );
            return 2;
        }
    };
    let benchmarks = match val.get("benchmarks").and_then(|v| v.as_array()) {
        Some(arr) if !arr.is_empty() => arr,
        _ => {
            eprintln!("benchy error: Suite config must contain a non-empty 'benchmarks' array");
            return 2;
        }
    };
    let defaults = val.get("defaults").and_then(|v| v.as_object());
    let def_runs = defaults
        .and_then(|m| m.get("runs"))
        .and_then(|v| v.as_u64())
        .unwrap_or(10) as usize;
    let def_warmup = defaults
        .and_then(|m| m.get("warmup"))
        .and_then(|v| v.as_u64())
        .unwrap_or(2) as usize;

    let mut any_fail = false;
    let mut entry_jsons = Vec::new();
    let mut terminal_lines = Vec::new();

    for (idx, item) in benchmarks.iter().enumerate() {
        let obj = match item.as_object() {
            Some(m) => m,
            None => {
                eprintln!("benchy error: Suite entry {} is not an object", idx);
                return 2;
            }
        };
        let name = obj
            .get("name")
            .and_then(|v| v.as_str())
            .unwrap_or("unnamed")
            .to_string();
        let cmd = match obj.get("cmd").and_then(|v| v.as_str()) {
            Some(c) => c.to_string(),
            None => {
                eprintln!("benchy error: Suite entry '{}' missing 'cmd'", name);
                return 2;
            }
        };
        let runs = obj
            .get("runs")
            .and_then(|v| v.as_u64())
            .map(|n| n as usize)
            .unwrap_or(def_runs)
            .max(1);
        let warmup = obj
            .get("warmup")
            .and_then(|v| v.as_u64())
            .map(|n| n as usize)
            .unwrap_or(def_warmup);
        let max_mean_ms = obj.get("max_mean_ms").and_then(|v| v.as_f64());
        let opts = RunOptions {
            runs,
            warmup,
            timeout_s: obj.get("timeout").and_then(|v| v.as_f64()),
            cwd: obj
                .get("cwd")
                .and_then(|v| v.as_str())
                .map(|s| s.to_string()),
            prepare: obj
                .get("prepare")
                .and_then(|v| v.as_str())
                .map(|s| s.to_string()),
            stdin_bytes: None,
            ignore_failure: obj
                .get("ignore_failure")
                .and_then(|v| v.as_bool())
                .unwrap_or(false),
            ops: obj.get("ops").and_then(|v| v.as_u64()),
            metric_regex: obj
                .get("metric_regex")
                .and_then(|v| v.as_str())
                .map(|s| s.to_string()),
            track_size: obj
                .get("track_size")
                .and_then(|v| v.as_str())
                .map(|s| s.to_string()),
            auto: obj.get("auto").and_then(|v| v.as_bool()).unwrap_or(false),
            max_runs: obj.get("max_runs").and_then(|v| v.as_u64()).unwrap_or(40) as usize,
            target_ci_pct: obj.get("target_ci").and_then(|v| v.as_f64()).unwrap_or(3.0),
        };
        match run_benchmark(&name, &cmd, &opts) {
            Ok(res) => {
                let mut verdict = "PASS";
                if let Some(limit) = max_mean_ms {
                    if res.stats.mean_ms > limit {
                        verdict = "REGRESSION";
                        any_fail = true;
                    }
                }
                terminal_lines.push(format!(
                    "  [{}] {}: mean={:.3}ms  p50={:.3}ms  p95={:.3}ms",
                    verdict, name, res.stats.mean_ms, res.stats.p50_ms, res.stats.p95_ms
                ));
                let max_str = match max_mean_ms {
                    Some(v) => fmt_f64(v),
                    None => "null".to_string(),
                };
                entry_jsons.push(format!(
                    "{{\"name\":{},\"verdict\":{},\"max_mean_ms\":{},\"result\":{}}}",
                    escape_json(&name),
                    escape_json(verdict),
                    max_str,
                    result_to_json(&res, None, None, None)
                ));
            }
            Err(e) => {
                eprintln!("benchy benchmark failure in suite '{}': {}", name, e);
                return e.exit_code();
            }
        }
    }

    let passed = !any_fail;
    if use_json {
        println!(
            "{{\"mode\":\"suite\",\"passed\":{},\"benchmarks\":[{}]}}",
            passed,
            entry_jsons.join(",")
        );
    } else {
        for line in terminal_lines {
            println!("{}", line);
        }
    }
    if passed {
        0
    } else {
        1
    }
}

fn run_cli(argv: &[String]) -> i32 {
    // Internal helper used by `benchy demo` so demo works identically on Linux, macOS, and Windows
    if argv.len() == 2 && argv[0] == "--_demo-sleep-file" {
        let ms: u64 = fs::read_to_string(&argv[1])
            .ok()
            .and_then(|s| s.trim().parse().ok())
            .unwrap_or(5);
        thread::sleep(Duration::from_millis(ms));
        return 0;
    }

    if argv.is_empty() || argv[0] == "--help" || argv[0] == "-h" {
        print_help(None);
        return 0;
    }
    if argv[0] == "--version" {
        println!("benchy {}", VERSION);
        return 0;
    }

    let sub = argv[0].as_str();
    let parsed = match parse_args(&argv[1..]) {
        Ok(p) => p,
        Err(e) => {
            eprintln!("benchy error: {}", e);
            return 2;
        }
    };

    if has_bool(&parsed, "--help") {
        print_help(Some(sub));
        return 0;
    }
    if has_bool(&parsed, "--version") {
        println!("benchy {}", VERSION);
        return 0;
    }

    let use_json = has_bool(&parsed, "--json")
        || parsed.flags.get("format").map(|s| s.as_str()) == Some("json");

    match sub {
        "doctor" => {
            if let Err(e) = validate_format(&parsed, &["terminal", "json"]) {
                eprintln!("benchy error: {}", e);
                return 2;
            }
            let report = run_doctor();
            if use_json {
                println!("{}", doctor_to_json(&report));
            } else {
                println!("{}", format_doctor_terminal(&report));
            }
            if has_bool(&parsed, "--strict") && report.readiness != "READY" {
                1
            } else {
                0
            }
        }
        "demo" => {
            let fmt = match validate_format(&parsed, &["terminal", "json", "markdown", "pr"]) {
                Ok(f) => f,
                Err(e) => {
                    eprintln!("benchy error: {}", e);
                    return 2;
                }
            };
            let runs = match parse_usize_flag(&parsed, "runs", 8, 1) {
                Ok(n) => n,
                Err(e) => {
                    eprintln!("benchy error: {}", e);
                    return 2;
                }
            };
            let warmup = match parse_usize_flag(&parsed, "warmup", 1, 0) {
                Ok(n) => n,
                Err(e) => {
                    eprintln!("benchy error: {}", e);
                    return 2;
                }
            };
            match run_demo(runs, warmup) {
                Ok(payload) => {
                    if use_json {
                        println!("{}", compare_to_json(&payload));
                    } else if fmt == "markdown" {
                        println!("{}", format_compare_markdown(&payload, false));
                    } else if fmt == "pr" {
                        println!("{}", format_compare_markdown(&payload, true));
                    } else {
                        println!("{}", format_compare_terminal(&payload));
                    }
                    0
                }
                Err(e) => {
                    eprintln!("benchy error: {}", e);
                    e.exit_code()
                }
            }
        }
        "run" => {
            let fmt = match validate_format(&parsed, &["terminal", "json", "markdown"]) {
                Ok(f) => f,
                Err(e) => {
                    eprintln!("benchy error: {}", e);
                    return 2;
                }
            };
            let cmd = match parsed.flags.get("cmd") {
                Some(c) if !c.trim().is_empty() => c,
                _ => {
                    eprintln!("benchy error: `benchy run` requires --cmd");
                    return 2;
                }
            };
            let opts = match build_opts(&parsed, 10, 2) {
                Ok(o) => o,
                Err(e) => {
                    eprintln!("benchy error: {}", e);
                    return 2;
                }
            };
            let label = parsed
                .flags
                .get("label")
                .map(|s| s.as_str())
                .unwrap_or("run");
            let git_sha = current_git_sha(Path::new("."));

            if let Some(param) = parsed.flags.get("param") {
                if parsed.flags.contains_key("save-baseline")
                    || parsed.flags.contains_key("history")
                    || parsed.flags.contains_key("badge")
                {
                    eprintln!("benchy error: --param cannot be combined with --save-baseline, --history, or --badge");
                    return 2;
                }
                let mut parts = param.splitn(2, '=');
                let key = parts.next().unwrap_or("").trim();
                let raw_vals = parts.next().unwrap_or("");
                let vals: Vec<&str> = raw_vals
                    .split(',')
                    .map(|s| s.trim())
                    .filter(|s| !s.is_empty())
                    .collect();
                if key.is_empty() || vals.len() < 2 {
                    eprintln!(
                        "benchy error: --param must look like name=v1,v2,v3 (at least 2 values)"
                    );
                    return 2;
                }
                let placeholder = format!("{{{}}}", key);
                if !cmd.contains(&placeholder) {
                    eprintln!(
                        "benchy error: --cmd must contain placeholder '{}' when using --param",
                        placeholder
                    );
                    return 2;
                }
                for v in &vals {
                    if has_shell_metachars(v) {
                        eprintln!(
                            "benchy error: --param value '{}' contains forbidden shell metacharacters",
                            v
                        );
                        return 2;
                    }
                }

                let mut points = Vec::new();
                let mut results: Vec<(String, BenchmarkResult)> = Vec::new();
                let mut entry_jsons = Vec::new();
                for val in &vals {
                    let expanded = cmd.replace(&placeholder, val);
                    let row_label = format!("{}[{}={}]", label, key, val);
                    match run_benchmark(&row_label, &expanded, &opts) {
                        Ok(res) => {
                            if let Ok(n) = val.parse::<f64>() {
                                points.push((n, res.stats.mean_ms));
                            }
                            entry_jsons.push(result_to_json(&res, None, None, Some(val)));
                            results.push((val.to_string(), res));
                        }
                        Err(e) => {
                            eprintln!("benchy benchmark failure: {}", e);
                            return e.exit_code();
                        }
                    }
                }
                if let Some(csv_path) = parsed.flags.get("export-csv") {
                    let csv_entries: Vec<(&str, &[f64])> = results
                        .iter()
                        .map(|(_, r)| (r.label.as_str(), r.samples_ms.as_slice()))
                        .collect();
                    if let Err(e) = write_output_file(csv_path, &export_csv(&csv_entries), "CSV") {
                        eprintln!("benchy error: {}", e);
                        return 2;
                    }
                }
                let (complexity, r2) = estimate_complexity(&points);
                if use_json {
                    println!(
                        "{{\"mode\":\"sweep\",\"param\":{},\"complexity\":{},\"r_squared\":{},\"entries\":[{}]}}",
                        escape_json(key),
                        escape_json(&complexity),
                        fmt_f64(r2),
                        entry_jsons.join(",")
                    );
                } else {
                    println!(
                        "benchy sweep ({}): estimated {} (R^2={:.4})",
                        key, complexity, r2
                    );
                    for (val, res) in &results {
                        println!(
                            "  {}={}: mean={:.3}ms  p50={:.3}ms  p95={:.3}ms",
                            key, val, res.stats.mean_ms, res.stats.p50_ms, res.stats.p95_ms
                        );
                    }
                }
                return 0;
            }

            match run_benchmark(label, cmd, &opts) {
                Ok(res) => {
                    if let Some(csv_path) = parsed.flags.get("export-csv") {
                        if let Err(e) = write_output_file(
                            csv_path,
                            &export_csv(&[(label, &res.samples_ms)]),
                            "CSV",
                        ) {
                            eprintln!("benchy error: {}", e);
                            return 2;
                        }
                    }
                    if let Some(badge_path) = parsed.flags.get("badge") {
                        if let Err(e) = write_output_file(
                            badge_path,
                            &render_svg_badge(label, 0.0, "PASS"),
                            "badge",
                        ) {
                            eprintln!("benchy error: {}", e);
                            return 2;
                        }
                    }
                    if let Some(base_path) = parsed.flags.get("save-baseline") {
                        if let Err(e) = write_output_file(
                            base_path,
                            &result_to_json(&res, Some("run"), git_sha.as_deref(), None),
                            "baseline",
                        ) {
                            eprintln!("benchy error: {}", e);
                            return 2;
                        }
                    }
                    if let Some(hist_path) = parsed.flags.get("history") {
                        if let Err(e) =
                            append_history(Path::new(hist_path), &res, git_sha.as_deref())
                        {
                            eprintln!("benchy error: {}", e);
                            return 2;
                        }
                    }
                    if use_json {
                        println!(
                            "{}",
                            result_to_json(&res, Some("run"), git_sha.as_deref(), None)
                        );
                    } else if fmt == "markdown" {
                        println!("{}", format_run_markdown(&res));
                    } else {
                        println!("{}", format_run_terminal(&res));
                    }
                    0
                }
                Err(e) => {
                    eprintln!("benchy benchmark failure: {}", e);
                    e.exit_code()
                }
            }
        }
        "compare" => {
            let fmt = match validate_format(&parsed, &["terminal", "json", "markdown", "pr"]) {
                Ok(f) => f,
                Err(e) => {
                    eprintln!("benchy error: {}", e);
                    return 2;
                }
            };
            if parsed.positional.len() < 2 || !parsed.flags.contains_key("cmd") {
                eprintln!("benchy error: `benchy compare` requires <refA> <refB> and --cmd");
                return 2;
            }
            let opts = match build_opts(&parsed, 10, 2) {
                Ok(o) => o,
                Err(e) => {
                    eprintln!("benchy error: {}", e);
                    return 2;
                }
            };
            let gate = match build_gate(&parsed) {
                Ok(g) => g,
                Err(e) => {
                    eprintln!("benchy error: {}", e);
                    return 2;
                }
            };
            let repo = parsed.flags.get("repo").map(|s| s.as_str()).unwrap_or(".");
            let cmd = &parsed.flags["cmd"];
            match compare_git_refs(
                Path::new(repo),
                &parsed.positional[0],
                &parsed.positional[1],
                cmd,
                &opts,
                parsed.flags.get("setup").map(|s| s.as_str()),
                &gate,
            ) {
                Ok(payload) => {
                    if let Some(csv_path) = parsed.flags.get("export-csv") {
                        if let Err(e) = write_output_file(
                            csv_path,
                            &export_csv(&[
                                (&payload.ref_a, &payload.baseline.samples_ms),
                                (&payload.ref_b, &payload.candidate.samples_ms),
                            ]),
                            "CSV",
                        ) {
                            eprintln!("benchy error: {}", e);
                            return 2;
                        }
                    }
                    if let Some(badge_path) = parsed.flags.get("badge") {
                        if let Err(e) = write_output_file(
                            badge_path,
                            &render_svg_badge(
                                &format!("{}..{}", payload.ref_a, payload.ref_b),
                                payload.comparison.delta_pct,
                                &payload.comparison.verdict,
                            ),
                            "badge",
                        ) {
                            eprintln!("benchy error: {}", e);
                            return 2;
                        }
                    }
                    if use_json {
                        println!("{}", compare_to_json(&payload));
                    } else if fmt == "markdown" {
                        println!("{}", format_compare_markdown(&payload, false));
                    } else if fmt == "pr" {
                        println!("{}", format_compare_markdown(&payload, true));
                    } else {
                        println!("{}", format_compare_terminal(&payload));
                    }
                    if payload.comparison.verdict == "REGRESSION"
                        || payload.comparison.verdict == "FAILED_EXPECTATION"
                    {
                        1
                    } else {
                        0
                    }
                }
                Err(e) => {
                    eprintln!("benchy error: {}", e);
                    e.exit_code()
                }
            }
        }
        "check" => {
            let fmt = match validate_format(&parsed, &["terminal", "json", "markdown", "pr"]) {
                Ok(f) => f,
                Err(e) => {
                    eprintln!("benchy error: {}", e);
                    return 2;
                }
            };
            let base_path = match parsed.flags.get("baseline") {
                Some(p) => p,
                None => {
                    eprintln!("benchy error: `benchy check` requires --baseline <file.json>");
                    return 2;
                }
            };
            let cmd = match parsed.flags.get("cmd") {
                Some(c) if !c.trim().is_empty() => c,
                _ => {
                    eprintln!("benchy error: `benchy check` requires --cmd");
                    return 2;
                }
            };
            let base = match load_baseline_json(base_path) {
                Ok(b) => b,
                Err(e) => {
                    eprintln!("benchy error: {}", e);
                    return 2;
                }
            };
            let opts = match build_opts(&parsed, 10, 2) {
                Ok(o) => o,
                Err(e) => {
                    eprintln!("benchy error: {}", e);
                    return 2;
                }
            };
            let mut gate = match build_gate(&parsed) {
                Ok(g) => g,
                Err(e) => {
                    eprintln!("benchy error: {}", e);
                    return 2;
                }
            };
            let cand_label = parsed
                .flags
                .get("label")
                .map(|s| s.as_str())
                .unwrap_or("candidate");
            match run_benchmark(cand_label, cmd, &opts) {
                Ok(cand) => {
                    gate.baseline_mem_kb = base.peak_rss_kb;
                    gate.candidate_mem_kb = cand.peak_rss_kb;
                    gate.baseline_size_bytes = base.tracked_size_bytes;
                    gate.candidate_size_bytes = cand.tracked_size_bytes;
                    let comparison = compare_samples(&base.samples_ms, &cand.samples_ms, &gate);
                    let payload = ComparePayload {
                        mode: "check".to_string(),
                        command: cmd.to_string(),
                        ref_a: base.label.clone(),
                        ref_b: cand.label.clone(),
                        sha_a: String::new(),
                        sha_b: current_git_sha(Path::new(".")).unwrap_or_default(),
                        baseline: base,
                        candidate: cand,
                        comparison,
                        interleaved_samples: 0,
                    };
                    if let Some(csv_path) = parsed.flags.get("export-csv") {
                        if let Err(e) = write_output_file(
                            csv_path,
                            &export_csv(&[
                                (&payload.baseline.label, &payload.baseline.samples_ms),
                                (&payload.candidate.label, &payload.candidate.samples_ms),
                            ]),
                            "CSV",
                        ) {
                            eprintln!("benchy error: {}", e);
                            return 2;
                        }
                    }
                    if let Some(badge_path) = parsed.flags.get("badge") {
                        if let Err(e) = write_output_file(
                            badge_path,
                            &render_svg_badge(
                                &payload.candidate.label,
                                payload.comparison.delta_pct,
                                &payload.comparison.verdict,
                            ),
                            "badge",
                        ) {
                            eprintln!("benchy error: {}", e);
                            return 2;
                        }
                    }
                    if use_json {
                        println!("{}", compare_to_json(&payload));
                    } else if fmt == "markdown" {
                        println!("{}", format_compare_markdown(&payload, false));
                    } else if fmt == "pr" {
                        println!("{}", format_compare_markdown(&payload, true));
                    } else {
                        println!("{}", format_compare_terminal(&payload));
                    }
                    if payload.comparison.verdict == "REGRESSION"
                        || payload.comparison.verdict == "FAILED_EXPECTATION"
                    {
                        1
                    } else {
                        0
                    }
                }
                Err(e) => {
                    eprintln!("benchy benchmark failure: {}", e);
                    e.exit_code()
                }
            }
        }
        "diff" => {
            let fmt = match validate_format(&parsed, &["terminal", "json", "markdown", "pr"]) {
                Ok(f) => f,
                Err(e) => {
                    eprintln!("benchy error: {}", e);
                    return 2;
                }
            };
            if parsed.cmd_list.len() < 2 {
                eprintln!("benchy error: `benchy diff` requires at least two --cmd flags");
                return 2;
            }
            let opts = match build_opts(&parsed, 10, 2) {
                Ok(o) => o,
                Err(e) => {
                    eprintln!("benchy error: {}", e);
                    return 2;
                }
            };
            let gate = match build_gate(&parsed) {
                Ok(g) => g,
                Err(e) => {
                    eprintln!("benchy error: {}", e);
                    return 2;
                }
            };
            let entries: Vec<(String, String, RunOptions)> = parsed
                .cmd_list
                .iter()
                .enumerate()
                .map(|(i, raw)| {
                    let (lbl, cmd) = parse_diff_cmd(raw, i);
                    (lbl, cmd, opts.clone())
                })
                .collect();
            match run_interleaved(
                &entries,
                opts.runs,
                opts.warmup,
                opts.auto,
                opts.max_runs,
                opts.target_ci_pct,
            ) {
                Ok((results, total)) => {
                    let mut comparisons = Vec::new();
                    for i in 1..results.len() {
                        let pair_gate = GateConfig {
                            baseline_mem_kb: results[0].peak_rss_kb,
                            candidate_mem_kb: results[i].peak_rss_kb,
                            baseline_size_bytes: results[0].tracked_size_bytes,
                            candidate_size_bytes: results[i].tracked_size_bytes,
                            ..gate.clone()
                        };
                        let cmp = compare_samples(
                            &results[0].samples_ms,
                            &results[i].samples_ms,
                            &pair_gate,
                        );
                        comparisons
                            .push((format!("{} vs {}", results[0].label, results[i].label), cmp));
                    }
                    let primary = &comparisons[0].1;
                    let any_failed = comparisons.iter().any(|(_, c)| {
                        c.verdict == "REGRESSION" || c.verdict == "FAILED_EXPECTATION"
                    });

                    if let Some(csv_path) = parsed.flags.get("export-csv") {
                        let csv_entries: Vec<(&str, &[f64])> = results
                            .iter()
                            .map(|r| (r.label.as_str(), r.samples_ms.as_slice()))
                            .collect();
                        if let Err(e) =
                            write_output_file(csv_path, &export_csv(&csv_entries), "CSV")
                        {
                            eprintln!("benchy error: {}", e);
                            return 2;
                        }
                    }
                    if let Some(badge_path) = parsed.flags.get("badge") {
                        if let Err(e) = write_output_file(
                            badge_path,
                            &render_svg_badge(
                                &format!("{} vs {}", results[0].label, results[1].label),
                                primary.delta_pct,
                                &primary.verdict,
                            ),
                            "badge",
                        ) {
                            eprintln!("benchy error: {}", e);
                            return 2;
                        }
                    }

                    if use_json {
                        let res_jsons: Vec<String> = results
                            .iter()
                            .map(|r| result_to_json(r, None, None, None))
                            .collect();
                        let extra_cmps = if comparisons.len() > 1 {
                            let arr: Vec<String> = comparisons
                                .iter()
                                .map(|(pair, c)| {
                                    format!(
                                        "{{\"pair\":{},\"comparison\":{}}}",
                                        escape_json(pair),
                                        comparison_to_json(c)
                                    )
                                })
                                .collect();
                            format!(",\"comparisons\":[{}]", arr.join(","))
                        } else {
                            String::new()
                        };
                        println!(
                            "{{\"mode\":\"diff\",\"entries\":[{}],\"comparison\":{}{},\"interleaved_samples\":{}}}",
                            res_jsons.join(","),
                            comparison_to_json(primary),
                            extra_cmps,
                            total
                        );
                    } else if fmt == "markdown" {
                        println!("{}", format_diff_markdown(&results, &comparisons, false));
                    } else if fmt == "pr" {
                        println!("{}", format_diff_markdown(&results, &comparisons, true));
                    } else {
                        println!("{}", format_diff_terminal(&results, &comparisons));
                    }
                    if any_failed {
                        1
                    } else {
                        0
                    }
                }
                Err(e) => {
                    eprintln!("benchy benchmark failure: {}", e);
                    e.exit_code()
                }
            }
        }
        "bisect" => {
            if let Err(e) = validate_format(&parsed, &["terminal", "json"]) {
                eprintln!("benchy error: {}", e);
                return 2;
            }
            if parsed.positional.len() < 2 || !parsed.flags.contains_key("cmd") {
                eprintln!("benchy error: `benchy bisect` requires <good> <bad> and --cmd");
                return 2;
            }
            let opts = match build_opts(&parsed, 10, 2) {
                Ok(o) => o,
                Err(e) => {
                    eprintln!("benchy error: {}", e);
                    return 2;
                }
            };
            let gate = match build_gate(&parsed) {
                Ok(g) => g,
                Err(e) => {
                    eprintln!("benchy error: {}", e);
                    return 2;
                }
            };
            let repo = parsed.flags.get("repo").map(|s| s.as_str()).unwrap_or(".");
            match bisect_performance(
                Path::new(repo),
                &parsed.positional[0],
                &parsed.positional[1],
                &parsed.flags["cmd"],
                &opts,
                parsed.flags.get("setup").map(|s| s.as_str()),
                &gate,
            ) {
                Ok(payload) => {
                    if use_json {
                        println!("{}", bisect_to_json(&payload));
                    } else {
                        println!(
                            "benchy bisect: first regressed commit is {} ({}) [{:+.2}%]",
                            payload.first_bad_short,
                            payload.first_bad_subject,
                            payload.comparison.delta_pct
                        );
                        for st in &payload.steps {
                            println!(
                                "  step {}: {} [{}] {:+.2}% — {}",
                                st.step, st.short, st.verdict, st.delta_pct, st.subject
                            );
                        }
                    }
                    0
                }
                Err(e) => {
                    eprintln!("benchy error: {}", e);
                    e.exit_code()
                }
            }
        }
        "suite" => {
            if let Err(e) = validate_format(&parsed, &["terminal", "json"]) {
                eprintln!("benchy error: {}", e);
                return 2;
            }
            let cfg = parsed
                .flags
                .get("config")
                .map(|s| s.as_str())
                .or_else(|| parsed.positional.first().map(|s| s.as_str()))
                .unwrap_or("benchy.json");
            run_suite_cmd(cfg, use_json)
        }
        _ => {
            eprintln!("benchy error: unknown subcommand '{}'", sub);
            2
        }
    }
}

fn main() {
    let args: Vec<String> = env::args().skip(1).collect();
    process::exit(run_cli(&args));
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_cli_version_and_unknown_subcommand() {
        assert_eq!(run_cli(&["--version".to_string()]), 0);
        assert_eq!(run_cli(&["--help".to_string()]), 0);
        assert_eq!(run_cli(&["run".to_string(), "--help".to_string()]), 0);
        assert_eq!(run_cli(&["bogus".to_string()]), 2);
    }

    #[test]
    fn test_cli_unknown_flag_and_validation() {
        assert_eq!(
            run_cli(&[
                "run".to_string(),
                "--cmd".to_string(),
                "true".to_string(),
                "--bogus".to_string()
            ]),
            2
        );
        assert_eq!(
            run_cli(&[
                "run".to_string(),
                "--cmd".to_string(),
                "true".to_string(),
                "--runs=0".to_string()
            ]),
            2
        );
        assert_eq!(
            run_cli(&[
                "run".to_string(),
                "--cmd".to_string(),
                "true".to_string(),
                "--timeout=-1".to_string()
            ]),
            2
        );
        assert_eq!(
            run_cli(&[
                "run".to_string(),
                "--cmd".to_string(),
                "true".to_string(),
                "--format=xml".to_string()
            ]),
            2
        );
    }

    #[test]
    fn test_cli_doctor_and_run() {
        assert_eq!(run_cli(&["doctor".to_string(), "--json".to_string()]), 0);
        assert_eq!(
            run_cli(&[
                "run".to_string(),
                "--cmd=true".to_string(),
                "--runs=3".to_string(),
                "--warmup=1".to_string(),
                "--json".to_string(),
            ]),
            0
        );
    }

    #[test]
    fn test_cli_missing_required_args() {
        assert_eq!(run_cli(&["run".to_string()]), 2);
        assert_eq!(run_cli(&["compare".to_string(), "main".to_string()]), 2);
    }

    #[test]
    fn test_diff_label_heuristic() {
        assert_eq!(
            parse_diff_cmd("fast=echo hi", 0),
            ("fast".to_string(), "echo hi".to_string())
        );
        assert_eq!(
            parse_diff_cmd("FOO=1 echo hi", 0),
            ("cmd1".to_string(), "FOO=1 echo hi".to_string())
        );
        assert_eq!(
            parse_diff_cmd("v1.2-a=echo hi", 1),
            ("v1.2-a".to_string(), "echo hi".to_string())
        );
    }

    #[test]
    fn test_svg_xml_escape_and_csv_sanitize() {
        let svg = render_svg_badge("<script>&\"'", 1.2, "UNKNOWN");
        assert!(!svg.contains("<script>"));
        assert!(svg.contains("&lt;script&gt;&amp;&quot;&#39;"));
        assert!(svg.contains("#57606a"));

        let csv = export_csv(&[("=CMD()", &[1.2345])]);
        assert!(csv.contains("\"'=CMD()\",0,1.2345\n"));
        let sp = reporter::sparkline(&[1.0, 2.0, 3.0, 4.0]);
        assert_eq!(sp.chars().count(), 4);
    }
}
