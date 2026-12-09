use std::fs;
use std::path::Path;
use std::process::Command;
use std::time::{SystemTime, UNIX_EPOCH};

fn benchy_bin() -> &'static str {
    env!("CARGO_BIN_EXE_benchy")
}

fn make_tmp_dir(tag: &str) -> std::path::PathBuf {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let dir = std::env::temp_dir().join(format!(
        "benchy-rust-it-{}-{}-{}",
        tag,
        std::process::id(),
        nanos
    ));
    fs::create_dir_all(&dir).unwrap();
    dir
}

fn git(args: &[&str], cwd: &Path) -> String {
    let out = Command::new("git")
        .args(args)
        .current_dir(cwd)
        .output()
        .expect("git failed");
    assert!(
        out.status.success(),
        "git {:?} failed: {}",
        args,
        String::from_utf8_lossy(&out.stderr)
    );
    String::from_utf8_lossy(&out.stdout).trim().to_string()
}

#[test]
fn test_integration_run_check_suite_and_exports() {
    let tmp = make_tmp_dir("run-check");
    let tracked = tmp.join("blob.bin");
    fs::write(&tracked, vec![b'x'; 512]).unwrap();
    let csv_path = tmp.join("samples.csv");
    let badge_path = tmp.join("badge.svg");
    let base_path = tmp.join("base.json");
    let hist_path = tmp.join("history.jsonl");

    let out = Command::new(benchy_bin())
        .args([
            "run",
            "--cmd",
            "echo score=12.5",
            "--runs",
            "3",
            "--warmup",
            "1",
            "--label",
            "=evil<tag>",
            "--ops",
            "500",
            "--metric-regex",
            "score=([0-9.]+)",
            "--track-size",
            tracked.to_str().unwrap(),
            "--export-csv",
            csv_path.to_str().unwrap(),
            "--badge",
            badge_path.to_str().unwrap(),
            "--save-baseline",
            base_path.to_str().unwrap(),
            "--history",
            hist_path.to_str().unwrap(),
            "--json",
        ])
        .output()
        .unwrap();
    assert_eq!(
        out.status.code(),
        Some(0),
        "stderr: {}",
        String::from_utf8_lossy(&out.stderr)
    );
    let stdout = String::from_utf8_lossy(&out.stdout);
    assert!(stdout.contains("\"mode\":\"run\""));
    assert!(stdout.contains("\"tracked_size_bytes\":512"));
    assert!(stdout.contains("\"mean_ms\":12.5"));

    let csv = fs::read_to_string(&csv_path).unwrap();
    assert!(csv.contains("'=evil<tag>"));
    let svg = fs::read_to_string(&badge_path).unwrap();
    assert!(svg.contains("&lt;tag&gt;") && !svg.contains("<tag>"));
    assert!(fs::read_to_string(&hist_path)
        .unwrap()
        .contains("=evil<tag>"));

    // check against saved baseline
    let chk = Command::new(benchy_bin())
        .args([
            "check",
            "--baseline",
            base_path.to_str().unwrap(),
            "--cmd",
            "echo ok",
            "--runs",
            "3",
            "--warmup",
            "0",
            "--threshold",
            "500",
            "--json",
        ])
        .output()
        .unwrap();
    assert_eq!(chk.status.code(), Some(0));
    assert!(String::from_utf8_lossy(&chk.stdout).contains("\"mode\":\"check\""));

    // suite
    let suite_cfg = tmp.join("benchy.json");
    fs::write(
        &suite_cfg,
        r#"{"defaults":{"runs":2,"warmup":0},"benchmarks":[{"name":"echo_test","cmd":"echo hi","max_mean_ms":5000}]}"#,
    )
    .unwrap();
    let su = Command::new(benchy_bin())
        .args(["suite", suite_cfg.to_str().unwrap(), "--json"])
        .output()
        .unwrap();
    assert_eq!(su.status.code(), Some(0));
    let su_out = String::from_utf8_lossy(&su.stdout);
    assert!(su_out.contains("\"mode\":\"suite\"") && su_out.contains("\"passed\":true"));

    let _ = fs::remove_dir_all(&tmp);
}

#[test]
fn test_integration_git_compare_bisect_and_demo() {
    let tmp = make_tmp_dir("git");
    git(&["init"], &tmp);
    git(&["checkout", "-B", "main"], &tmp);
    git(&["config", "user.email", "test@benchy.dev"], &tmp);
    git(&["config", "user.name", "benchy test"], &tmp);
    git(&["config", "commit.gpgsign", "false"], &tmp);

    let mut shas = Vec::new();
    for (idx, ms) in [2, 2, 40, 40].iter().enumerate() {
        fs::write(tmp.join("delay.txt"), format!("{}\n", ms)).unwrap();
        fs::write(tmp.join("step.txt"), format!("{}\n", idx)).unwrap();
        git(&["add", "."], &tmp);
        git(
            &["commit", "--no-gpg-sign", "-m", &format!("step {}", idx)],
            &tmp,
        );
        shas.push(git(&["rev-parse", "HEAD"], &tmp));
    }

    let dirty = tmp.join("dirty.txt");
    fs::write(&dirty, "untouched").unwrap();
    let cmd = format!("\"{}\" --_demo-sleep-file delay.txt", benchy_bin());

    let cmp = Command::new(benchy_bin())
        .args([
            "compare",
            &shas[0],
            &shas[2],
            "--repo",
            tmp.to_str().unwrap(),
            "--cmd",
            &cmd,
            "--runs",
            "4",
            "--warmup",
            "1",
            "--threshold",
            "10",
            "--json",
        ])
        .output()
        .unwrap();
    assert_eq!(cmp.status.code(), Some(1));
    assert!(String::from_utf8_lossy(&cmp.stdout).contains("\"verdict\":\"REGRESSION\""));
    assert_eq!(fs::read_to_string(&dirty).unwrap(), "untouched");
    assert_eq!(git(&["worktree", "list"], &tmp).lines().count(), 1);

    let bi = Command::new(benchy_bin())
        .args([
            "bisect",
            &shas[0],
            &shas[3],
            "--repo",
            tmp.to_str().unwrap(),
            "--cmd",
            &cmd,
            "--runs",
            "4",
            "--warmup",
            "1",
            "--threshold",
            "10",
            "--json",
        ])
        .output()
        .unwrap();
    assert_eq!(
        bi.status.code(),
        Some(0),
        "stderr: {}",
        String::from_utf8_lossy(&bi.stderr)
    );
    let bi_out = String::from_utf8_lossy(&bi.stdout);
    assert!(bi_out.contains(&format!("\"first_bad_commit\":\"{}\"", shas[2])));
    assert!(bi_out.contains("\"steps\":["));

    let demo = Command::new(benchy_bin())
        .args(["demo", "--runs", "4", "--warmup", "1", "--json"])
        .output()
        .unwrap();
    assert_eq!(demo.status.code(), Some(0));
    assert!(String::from_utf8_lossy(&demo.stdout).contains("\"verdict\":\"REGRESSION\""));

    let _ = fs::remove_dir_all(&tmp);
}
