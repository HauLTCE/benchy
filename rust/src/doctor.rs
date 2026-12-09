//! Environment preflight diagnostics (`benchy doctor`) in pure Rust stdlib.

use std::collections::BTreeSet;
use std::env;
use std::fs;
use std::thread;

#[derive(Debug, Clone)]
pub struct EnvInfo {
    pub os: String,
    pub arch: String,
    pub cpu_count: usize,
    pub runtime: String,
}

#[derive(Debug, Clone)]
pub struct DoctorCheck {
    pub name: String,
    pub status: String,
    pub value: String,
    pub advice: String,
}

#[derive(Debug, Clone)]
pub struct DoctorReport {
    pub readiness: String,
    pub os: String,
    pub arch: String,
    pub cpu_count: usize,
    pub checks: Vec<DoctorCheck>,
}

pub fn normalize_os() -> String {
    match env::consts::OS {
        "macos" => "macos".to_string(),
        "windows" => "windows".to_string(),
        "linux" => "linux".to_string(),
        other => other.to_string(),
    }
}

pub fn normalize_arch() -> String {
    match env::consts::ARCH {
        "x86_64" | "amd64" => "x86_64".to_string(),
        "aarch64" | "arm64" => "aarch64".to_string(),
        other => other.to_string(),
    }
}

pub fn environment_info() -> EnvInfo {
    let cpu_count = thread::available_parallelism()
        .map(|n| n.get())
        .unwrap_or(1);
    EnvInfo {
        os: normalize_os(),
        arch: normalize_arch(),
        cpu_count,
        runtime: "rust".to_string(),
    }
}

pub fn run_doctor() -> DoctorReport {
    let env_info = environment_info();
    let cpu_count = env_info.cpu_count;
    let mut checks = Vec::new();

    // 1. CPU load average (Linux /proc/loadavg)
    if let Ok(loadavg) = fs::read_to_string("/proc/loadavg") {
        if let Some(first) = loadavg.split_whitespace().next() {
            if let Ok(load1) = first.parse::<f64>() {
                let ratio = load1 / (cpu_count.max(1) as f64);
                let (status, advice) = if ratio <= 0.5 {
                    ("ok", "")
                } else if ratio <= 1.0 {
                    (
                        "warn",
                        "Moderate background CPU load; close heavy apps or increase --runs.",
                    )
                } else {
                    (
                        "fail",
                        "High background CPU load (>1.0 per core); benchmark results will be noisy.",
                    )
                };
                checks.push(DoctorCheck {
                    name: "cpu_load".to_string(),
                    status: status.to_string(),
                    value: format!("{:.2} / {} cores (ratio {:.2})", load1, cpu_count, ratio),
                    advice: advice.to_string(),
                });
            }
        }
    }

    // 2. CPU scaling governors across all online CPUs (Linux)
    if let Ok(entries) = fs::read_dir("/sys/devices/system/cpu") {
        let mut governors = BTreeSet::new();
        for entry in entries.flatten() {
            let name = entry.file_name();
            let s = name.to_string_lossy();
            if s.starts_with("cpu") && s.len() > 3 && s[3..].chars().all(|c| c.is_ascii_digit()) {
                let gov_path = entry.path().join("cpufreq/scaling_governor");
                if let Ok(gov) = fs::read_to_string(gov_path) {
                    let g = gov.trim().to_string();
                    if !g.is_empty() {
                        governors.insert(g);
                    }
                }
            }
        }
        if !governors.is_empty() {
            let all_perf = governors.len() == 1 && governors.contains("performance");
            let val: Vec<String> = governors.into_iter().collect();
            checks.push(DoctorCheck {
                name: "cpu_governor".to_string(),
                status: if all_perf { "ok" } else { "warn" }.to_string(),
                value: val.join(", "),
                advice: if all_perf {
                    String::new()
                } else {
                    "Switch all CPUs to 'performance' governor if possible.".to_string()
                },
            });
        }
    }

    // 3. Debug environment variables (check non-empty)
    let mut debug_flags = Vec::new();
    for var in [
        "PYTHONDEBUG",
        "PYTHONDEVMODE",
        "DEBUG",
        "RUST_LOG",
        "NODE_OPTIONS",
    ] {
        if let Ok(val) = env::var(var) {
            if !val.trim().is_empty() {
                debug_flags.push(var.to_string());
            }
        }
    }
    if let Ok(val) = env::var("NODE_ENV") {
        if val.trim() == "development" {
            debug_flags.push("NODE_ENV=development".to_string());
        }
    }
    checks.push(DoctorCheck {
        name: "debug_env".to_string(),
        status: if debug_flags.is_empty() { "ok" } else { "warn" }.to_string(),
        value: if debug_flags.is_empty() {
            "clean".to_string()
        } else {
            debug_flags.join(", ")
        },
        advice: if debug_flags.is_empty() {
            String::new()
        } else {
            "Unset debug env vars to avoid extra logging overhead.".to_string()
        },
    });

    // 4. CPU core count
    checks.push(DoctorCheck {
        name: "cpu_cores".to_string(),
        status: if cpu_count >= 2 { "ok" } else { "warn" }.to_string(),
        value: cpu_count.to_string(),
        advice: if cpu_count >= 2 {
            String::new()
        } else {
            "Single-core runner: increase --runs for tighter intervals.".to_string()
        },
    });

    let warnings = checks.iter().filter(|c| c.status == "warn").count();
    let failures = checks.iter().filter(|c| c.status == "fail").count();
    let readiness = if failures == 0 && warnings == 0 {
        "READY"
    } else if failures == 0 {
        "NOISY"
    } else {
        "UNSTABLE"
    };

    DoctorReport {
        readiness: readiness.to_string(),
        os: env_info.os,
        arch: env_info.arch,
        cpu_count,
        checks,
    }
}
