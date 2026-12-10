//! Isolated git worktree management with RAII Drop cleanup, compare, bisect, and demo.

use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

use crate::runner::{run_interleaved, run_setup_command, BenchError, BenchmarkResult, RunOptions};
use crate::stats::{compare_samples, ComparisonResult, GateConfig};

static TMP_COUNTER: AtomicU64 = AtomicU64::new(0);

#[derive(Debug, Clone)]
pub struct ComparePayload {
    pub mode: String,
    pub command: String,
    pub ref_a: String,
    pub ref_b: String,
    pub sha_a: String,
    pub sha_b: String,
    pub baseline: BenchmarkResult,
    pub candidate: BenchmarkResult,
    pub comparison: ComparisonResult,
    pub interleaved_samples: usize,
}

#[derive(Debug, Clone)]
pub struct BisectStep {
    pub step: usize,
    pub commit: String,
    pub short: String,
    pub subject: String,
    pub verdict: String,
    pub delta_pct: f64,
}

#[derive(Debug, Clone)]
pub struct BisectPayload {
    pub good_ref: String,
    pub bad_ref: String,
    pub commits_scanned: usize,
    pub steps_count: usize,
    pub steps: Vec<BisectStep>,
    pub first_bad_commit: String,
    pub first_bad_short: String,
    pub first_bad_subject: String,
    pub comparison: ComparisonResult,
}

fn git(args: &[&str], cwd: &Path) -> Result<String, BenchError> {
    let out = Command::new("git")
        .args(args)
        .current_dir(cwd)
        .output()
        .map_err(|e| BenchError::Config(format!("Failed to execute git: {}", e)))?;
    if !out.status.success() {
        let err = String::from_utf8_lossy(&out.stderr).trim().to_string();
        return Err(BenchError::Config(if err.is_empty() {
            format!("git {:?} failed", args)
        } else {
            err
        }));
    }
    Ok(String::from_utf8_lossy(&out.stdout).trim().to_string())
}

fn git_ok(args: &[&str], cwd: &Path) -> bool {
    Command::new("git")
        .args(args)
        .current_dir(cwd)
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map(|s| s.success())
        .unwrap_or(false)
}

pub fn resolve_repo_root(cwd: &Path) -> Result<PathBuf, BenchError> {
    Ok(PathBuf::from(git(&["rev-parse", "--show-toplevel"], cwd)?))
}

pub fn resolve_ref(repo_root: &Path, r: &str) -> Result<String, BenchError> {
    let spec = format!("{}^{{commit}}", r);
    git(&["rev-parse", "--verify", &spec], repo_root)
}

pub fn current_git_sha(cwd: &Path) -> Option<String> {
    git(&["rev-parse", "HEAD"], cwd).ok()
}

fn unique_tmp_dir(prefix: &str) -> Result<PathBuf, BenchError> {
    let base = env::temp_dir();
    let pid = std::process::id();
    for _ in 0..100 {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let seq = TMP_COUNTER.fetch_add(1, Ordering::Relaxed);
        let dir = base.join(format!("{}-{}-{}-{}", prefix, pid, nanos, seq));
        match fs::create_dir(&dir) {
            Ok(()) => return Ok(dir),
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => continue,
            Err(e) => {
                return Err(BenchError::Config(format!(
                    "Failed to create temp directory: {}",
                    e
                )))
            }
        }
    }
    Err(BenchError::Config(
        "Failed to allocate unique temporary directory.".to_string(),
    ))
}

struct WorktreeGuard {
    repo_root: PathBuf,
    base_tmp: PathBuf,
    created: Vec<PathBuf>,
}

impl WorktreeGuard {
    fn add_worktree(&mut self, name: &str, sha: &str) -> Result<PathBuf, BenchError> {
        let wt = self.base_tmp.join(name);
        let wt_str = wt.to_string_lossy().to_string();
        git(
            &["worktree", "add", "--detach", &wt_str, sha],
            &self.repo_root,
        )?;
        self.created.push(wt.clone());
        Ok(wt)
    }

    fn remove_worktree(&mut self, wt: &Path) {
        let _ = Command::new("git")
            .args(["worktree", "remove", "--force"])
            .arg(wt)
            .current_dir(&self.repo_root)
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
        self.created.retain(|p| p != wt);
    }
}

impl Drop for WorktreeGuard {
    fn drop(&mut self) {
        for wt in self.created.iter().rev() {
            let _ = Command::new("git")
                .args(["worktree", "remove", "--force"])
                .arg(wt)
                .current_dir(&self.repo_root)
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .status();
        }
        let _ = fs::remove_dir_all(&self.base_tmp);
    }
}

fn resolve_subdir(wt: &Path, rel_sub: &Path, ref_label: &str) -> Result<PathBuf, BenchError> {
    if rel_sub.as_os_str().is_empty() {
        return Ok(wt.to_path_buf());
    }
    let candidate = wt.join(rel_sub);
    if !candidate.exists() {
        return Err(BenchError::Config(format!(
            "Subdirectory '{}' does not exist in ref '{}'.",
            rel_sub.display(),
            ref_label
        )));
    }
    Ok(candidate)
}

#[allow(clippy::too_many_arguments)]
fn compare_prepared_worktrees(
    run_a: &Path,
    run_b: &Path,
    ref_a: &str,
    ref_b: &str,
    sha_a: &str,
    sha_b: &str,
    command: &str,
    opts: &RunOptions,
    gate: &GateConfig,
) -> Result<ComparePayload, BenchError> {
    let mut opts_a = opts.clone();
    opts_a.cwd = Some(run_a.to_string_lossy().to_string());
    let mut opts_b = opts.clone();
    opts_b.cwd = Some(run_b.to_string_lossy().to_string());

    let entries = vec![
        (ref_a.to_string(), command.to_string(), opts_a),
        (ref_b.to_string(), command.to_string(), opts_b),
    ];
    let (results, total) = run_interleaved(
        &entries,
        opts.runs,
        opts.warmup,
        opts.auto,
        opts.max_runs,
        opts.target_ci_pct,
    )?;

    let full_gate = GateConfig {
        threshold_pct: gate.threshold_pct,
        alpha: gate.alpha,
        expect_faster_pct: gate.expect_faster_pct,
        baseline_mem_kb: results[0].peak_rss_kb.or(gate.baseline_mem_kb),
        candidate_mem_kb: results[1].peak_rss_kb.or(gate.candidate_mem_kb),
        max_mem_increase_pct: gate.max_mem_increase_pct,
        baseline_size_bytes: results[0].tracked_size_bytes.or(gate.baseline_size_bytes),
        candidate_size_bytes: results[1].tracked_size_bytes.or(gate.candidate_size_bytes),
        max_size_increase_pct: gate.max_size_increase_pct,
    };
    let comparison = compare_samples(&results[0].samples_ms, &results[1].samples_ms, &full_gate);

    Ok(ComparePayload {
        mode: "compare".to_string(),
        command: command.to_string(),
        ref_a: ref_a.to_string(),
        ref_b: ref_b.to_string(),
        sha_a: sha_a.to_string(),
        sha_b: sha_b.to_string(),
        baseline: results[0].clone(),
        candidate: results[1].clone(),
        comparison,
        interleaved_samples: total,
    })
}

pub fn compare_git_refs(
    repo_dir: &Path,
    ref_a: &str,
    ref_b: &str,
    command: &str,
    opts: &RunOptions,
    setup_cmd: Option<&str>,
    gate: &GateConfig,
) -> Result<ComparePayload, BenchError> {
    let repo_root = resolve_repo_root(repo_dir)?;
    let sha_a = resolve_ref(&repo_root, ref_a)?;
    let sha_b = resolve_ref(&repo_root, ref_b)?;
    let abs_root = fs::canonicalize(&repo_root).unwrap_or_else(|_| repo_root.clone());
    let abs_dir = fs::canonicalize(repo_dir).unwrap_or_else(|_| repo_dir.to_path_buf());
    let rel_sub = abs_dir.strip_prefix(&abs_root).unwrap_or(Path::new(""));

    let base_tmp = unique_tmp_dir("benchy-wt")?;
    let mut guard = WorktreeGuard {
        repo_root: repo_root.clone(),
        base_tmp,
        created: Vec::new(),
    };

    let wt_a = guard.add_worktree(&format!("wt_0_{}", &sha_a[..8.min(sha_a.len())]), &sha_a)?;
    let wt_b = guard.add_worktree(&format!("wt_1_{}", &sha_b[..8.min(sha_b.len())]), &sha_b)?;

    let run_a = resolve_subdir(&wt_a, rel_sub, ref_a)?;
    let run_b = resolve_subdir(&wt_b, rel_sub, ref_b)?;

    if let Some(setup) = setup_cmd {
        run_setup_command(setup, &run_a, opts.timeout_s)?;
        run_setup_command(setup, &run_b, opts.timeout_s)?;
    }

    compare_prepared_worktrees(
        &run_a, &run_b, ref_a, ref_b, &sha_a, &sha_b, command, opts, gate,
    )
}

pub fn bisect_performance(
    repo_dir: &Path,
    good_ref: &str,
    bad_ref: &str,
    command: &str,
    opts: &RunOptions,
    setup_cmd: Option<&str>,
    gate: &GateConfig,
) -> Result<BisectPayload, BenchError> {
    let repo_root = resolve_repo_root(repo_dir)?;
    let good_sha = resolve_ref(&repo_root, good_ref)?;
    let bad_sha = resolve_ref(&repo_root, bad_ref)?;

    if !git_ok(
        &["merge-base", "--is-ancestor", &good_sha, &bad_sha],
        &repo_root,
    ) {
        return Err(BenchError::Config(format!(
            "'{}' ({}) is not an ancestor of '{}' ({}).",
            good_ref,
            &good_sha[..8.min(good_sha.len())],
            bad_ref,
            &bad_sha[..8.min(bad_sha.len())]
        )));
    }

    let range = format!("{}..{}", good_sha, bad_sha);
    let mut out = git(
        &["rev-list", "--first-parent", "--reverse", &range],
        &repo_root,
    )?;
    if out.is_empty() {
        out = git(
            &["rev-list", "--reverse", "--ancestry-path", &range],
            &repo_root,
        )?;
    }
    if out.is_empty() {
        out = git(&["rev-list", "--reverse", &range], &repo_root)?;
    }
    let mut commits = vec![good_sha.clone()];
    for line in out.lines() {
        let s = line.trim();
        if !s.is_empty() {
            commits.push(s.to_string());
        }
    }
    if commits.len() < 2 {
        return Err(BenchError::Config(format!(
            "Need at least 2 commits between {} and {}",
            good_ref, bad_ref
        )));
    }

    let abs_root = fs::canonicalize(&repo_root).unwrap_or_else(|_| repo_root.clone());
    let abs_dir = fs::canonicalize(repo_dir).unwrap_or_else(|_| repo_dir.to_path_buf());
    let rel_sub = abs_dir.strip_prefix(&abs_root).unwrap_or(Path::new(""));

    let base_tmp = unique_tmp_dir("benchy-bisect")?;
    let mut guard = WorktreeGuard {
        repo_root: repo_root.clone(),
        base_tmp,
        created: Vec::new(),
    };

    // Keep good_sha worktree alive across all bisect steps
    let wt_good = guard.add_worktree("wt_good", &good_sha)?;
    let run_good = resolve_subdir(&wt_good, rel_sub, good_ref)?;
    if let Some(setup) = setup_cmd {
        run_setup_command(setup, &run_good, opts.timeout_s)?;
    }

    // Verify bad_ref is actually regressed vs good_ref before bisecting
    let wt_bad = guard.add_worktree("wt_bad_check", &bad_sha)?;
    let run_bad = resolve_subdir(&wt_bad, rel_sub, bad_ref)?;
    if let Some(setup) = setup_cmd {
        run_setup_command(setup, &run_bad, opts.timeout_s)?;
    }
    let bad_check = compare_prepared_worktrees(
        &run_good, &run_bad, good_ref, bad_ref, &good_sha, &bad_sha, command, opts, gate,
    )?;
    guard.remove_worktree(&wt_bad);
    if bad_check.comparison.verdict != "REGRESSION" {
        return Err(BenchError::Config(format!(
            "Bad ref '{}' did not reproduce a regression vs '{}' (verdict: {}, delta: {:+.2}%).",
            bad_ref, good_ref, bad_check.comparison.verdict, bad_check.comparison.delta_pct
        )));
    }

    let mut lo = 0usize;
    let mut hi = commits.len() - 1;
    let mut steps: Vec<BisectStep> = Vec::new();
    let mut step_idx = 0usize;

    while hi - lo > 1 {
        let mid = (lo + hi) / 2;
        step_idx += 1;
        let mid_sha = &commits[mid];
        let wt_mid = guard.add_worktree(&format!("wt_mid_{}", step_idx), mid_sha)?;
        let run_mid = resolve_subdir(&wt_mid, rel_sub, mid_sha)?;
        if let Some(setup) = setup_cmd {
            run_setup_command(setup, &run_mid, opts.timeout_s)?;
        }

        let mut res = compare_prepared_worktrees(
            &run_good, &run_mid, &good_sha, mid_sha, &good_sha, mid_sha, command, opts, gate,
        )?;
        if res.comparison.verdict == "INCONCLUSIVE" {
            let mut retry_opts = opts.clone();
            retry_opts.runs = (opts.runs * 2).max(10);
            res = compare_prepared_worktrees(
                &run_good,
                &run_mid,
                &good_sha,
                mid_sha,
                &good_sha,
                mid_sha,
                command,
                &retry_opts,
                gate,
            )?;
        }
        guard.remove_worktree(&wt_mid);

        let subject = git(&["log", "-1", "--pretty=%s", mid_sha], &repo_root).unwrap_or_default();
        let short = mid_sha[..10.min(mid_sha.len())].to_string();
        let verdict = res.comparison.verdict.clone();
        steps.push(BisectStep {
            step: step_idx,
            commit: mid_sha.clone(),
            short: short.clone(),
            subject,
            verdict: verdict.clone(),
            delta_pct: res.comparison.delta_pct,
        });

        if verdict == "INCONCLUSIVE" {
            return Err(BenchError::Config(format!(
                "Bisect aborted at step {} (commit {}): comparison remained INCONCLUSIVE after retry. Increase --runs or adjust --threshold/--alpha.",
                step_idx, short
            )));
        }
        if verdict == "REGRESSION" {
            hi = mid;
        } else {
            lo = mid;
        }
    }

    let culprit = commits[hi].clone();
    let prev = commits[hi - 1].clone();
    let subject = git(&["log", "-1", "--pretty=%s", &culprit], &repo_root)?;

    let wt_prev = guard.add_worktree("wt_final_prev", &prev)?;
    let wt_culprit = guard.add_worktree("wt_final_culprit", &culprit)?;
    let run_prev = resolve_subdir(&wt_prev, rel_sub, &prev)?;
    let run_culprit = resolve_subdir(&wt_culprit, rel_sub, &culprit)?;
    if let Some(setup) = setup_cmd {
        run_setup_command(setup, &run_prev, opts.timeout_s)?;
        run_setup_command(setup, &run_culprit, opts.timeout_s)?;
    }
    let final_cmp = compare_prepared_worktrees(
        &run_prev,
        &run_culprit,
        &prev,
        &culprit,
        &prev,
        &culprit,
        command,
        opts,
        gate,
    )?;

    Ok(BisectPayload {
        good_ref: good_ref.to_string(),
        bad_ref: bad_ref.to_string(),
        commits_scanned: commits.len(),
        steps_count: steps.len(),
        steps,
        first_bad_short: culprit[..10.min(culprit.len())].to_string(),
        first_bad_commit: culprit,
        first_bad_subject: subject,
        comparison: final_cmp.comparison,
    })
}

pub fn run_demo(runs: usize, warmup: usize) -> Result<ComparePayload, BenchError> {
    let tmp = unique_tmp_dir("benchy-demo")?;
    let exe = env::current_exe()
        .map_err(|e| BenchError::Config(format!("Failed to locate benchy executable: {}", e)))?;
    let exe_str = exe.to_string_lossy().to_string();

    let result = (|| -> Result<ComparePayload, BenchError> {
        git(&["init"], &tmp)?;
        git(&["checkout", "-B", "main"], &tmp)?;
        git(&["config", "user.email", "demo@benchy.dev"], &tmp)?;
        git(&["config", "user.name", "benchy demo"], &tmp)?;
        git(&["config", "commit.gpgsign", "false"], &tmp)?;

        let delay_file = tmp.join("delay.txt");
        fs::write(&delay_file, "5\n").map_err(|e| BenchError::Config(e.to_string()))?;
        git(&["add", "delay.txt"], &tmp)?;
        git(&["commit", "--no-gpg-sign", "-m", "fast baseline"], &tmp)?;

        git(&["checkout", "-b", "regressed"], &tmp)?;
        fs::write(&delay_file, "60\n").map_err(|e| BenchError::Config(e.to_string()))?;
        git(&["add", "delay.txt"], &tmp)?;
        git(
            &["commit", "--no-gpg-sign", "-m", "accidental slowdown"],
            &tmp,
        )?;

        let opts = RunOptions {
            runs,
            warmup,
            ..Default::default()
        };
        let gate = GateConfig {
            threshold_pct: 10.0,
            alpha: 0.05,
            ..Default::default()
        };
        let cmd = format!("\"{}\" --_demo-sleep-file delay.txt", exe_str);
        let mut payload = compare_git_refs(&tmp, "main", "regressed", &cmd, &opts, None, &gate)?;
        payload.mode = "demo".to_string();
        Ok(payload)
    })();
    let _ = fs::remove_dir_all(&tmp);
    result
}
