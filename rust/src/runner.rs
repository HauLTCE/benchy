//! Subprocess benchmark runner for benchy (pure Rust stdlib).

use std::fmt;
use std::fs;
use std::io::{Read, Write};
use std::path::Path;
use std::process::{Command, Stdio};
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, Instant};

use crate::doctor::{environment_info, EnvInfo};
use crate::stats::{mean, round_half_away, sample_variance, summarize, SummaryStats};

#[cfg(unix)]
use std::os::unix::process::CommandExt;
#[cfg(windows)]
use std::os::windows::process::CommandExt;

#[cfg(unix)]
extern "C" {
    fn setpgid(pid: i32, pgid: i32) -> i32;
    fn kill(pid: i32, sig: i32) -> i32;
}

#[derive(Debug, Clone)]
pub enum BenchError {
    Command(String),
    Config(String),
}

impl BenchError {
    pub fn exit_code(&self) -> i32 {
        match self {
            BenchError::Command(_) => 1,
            BenchError::Config(_) => 2,
        }
    }
}

impl fmt::Display for BenchError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            BenchError::Command(s) | BenchError::Config(s) => write!(f, "{}", s),
        }
    }
}

#[derive(Debug, Clone)]
pub struct RunOptions {
    pub runs: usize,
    pub warmup: usize,
    pub timeout_s: Option<f64>,
    pub cwd: Option<String>,
    pub prepare: Option<String>,
    pub stdin_bytes: Option<Vec<u8>>,
    pub ignore_failure: bool,
    pub ops: Option<u64>,
    pub metric_regex: Option<String>,
    pub track_size: Option<String>,
    pub auto: bool,
    pub max_runs: usize,
    pub target_ci_pct: f64,
}

impl Default for RunOptions {
    fn default() -> Self {
        Self {
            runs: 10,
            warmup: 2,
            timeout_s: None,
            cwd: None,
            prepare: None,
            stdin_bytes: None,
            ignore_failure: false,
            ops: None,
            metric_regex: None,
            track_size: None,
            auto: false,
            max_runs: 40,
            target_ci_pct: 3.0,
        }
    }
}

#[derive(Debug, Clone)]
pub struct SampleRecord {
    pub wall_ms: f64,
    pub exit_code: i32,
    pub custom_metric: Option<f64>,
    pub tracked_size_bytes: Option<u64>,
}

#[derive(Debug, Clone)]
pub struct BenchmarkResult {
    pub label: String,
    pub command: String,
    pub stats: SummaryStats,
    pub samples_ms: Vec<f64>,
    pub user_mean_ms: Option<f64>,
    pub sys_mean_ms: Option<f64>,
    pub peak_rss_kb: Option<f64>,
    pub ops_per_sec: Option<f64>,
    pub ns_per_op: Option<f64>,
    pub custom_metric_stats: Option<SummaryStats>,
    pub tracked_size_bytes: Option<u64>,
    pub failed_runs: usize,
    pub environment: EnvInfo,
}

// ---------------------------------------------------------------------------
// Minimal zero-dependency regex matcher for --metric-regex
// ---------------------------------------------------------------------------

#[derive(Clone, Debug)]
enum CharMatcher {
    Any,
    Literal(char),
    Digit(bool),
    Word(bool),
    Space(bool),
    Class {
        negated: bool,
        items: Vec<ClassItem>,
    },
}

#[derive(Clone, Debug)]
enum ClassItem {
    Single(char),
    Range(char, char),
    Digit(bool),
    Word(bool),
    Space(bool),
}

impl CharMatcher {
    fn matches(&self, ch: char) -> bool {
        match self {
            CharMatcher::Any => ch != '\n',
            CharMatcher::Literal(c) => *c == ch,
            CharMatcher::Digit(neg) => ch.is_ascii_digit() ^ neg,
            CharMatcher::Word(neg) => (ch.is_ascii_alphanumeric() || ch == '_') ^ neg,
            CharMatcher::Space(neg) => ch.is_whitespace() ^ neg,
            CharMatcher::Class { negated, items } => {
                let mut hit = false;
                for it in items {
                    let m = match it {
                        ClassItem::Single(c) => *c == ch,
                        ClassItem::Range(a, b) => ch >= *a && ch <= *b,
                        ClassItem::Digit(n) => ch.is_ascii_digit() ^ n,
                        ClassItem::Word(n) => (ch.is_ascii_alphanumeric() || ch == '_') ^ n,
                        ClassItem::Space(n) => ch.is_whitespace() ^ n,
                    };
                    if m {
                        hit = true;
                        break;
                    }
                }
                hit ^ negated
            }
        }
    }
}

#[derive(Clone, Debug)]
enum RegexNode {
    Seq(Vec<RegexNode>),
    Alt(Vec<RegexNode>),
    Atom(CharMatcher),
    AnchorStart,
    AnchorEnd,
    Group {
        index: Option<usize>,
        node: Box<RegexNode>,
    },
    Repeat {
        node: Box<RegexNode>,
        min: usize,
        max: Option<usize>,
        lazy: bool,
    },
}

struct RegexParser {
    chars: Vec<char>,
    pos: usize,
    groups: usize,
}

impl RegexParser {
    fn new(pat: &str) -> Self {
        Self {
            chars: pat.chars().collect(),
            pos: 0,
            groups: 0,
        }
    }

    fn peek(&self) -> Option<char> {
        self.chars.get(self.pos).copied()
    }

    fn parse_alt(&mut self) -> Result<RegexNode, String> {
        let mut branches = vec![self.parse_seq()?];
        while self.peek() == Some('|') {
            self.pos += 1;
            branches.push(self.parse_seq()?);
        }
        if branches.len() == 1 {
            Ok(branches.pop().unwrap())
        } else {
            Ok(RegexNode::Alt(branches))
        }
    }

    fn parse_seq(&mut self) -> Result<RegexNode, String> {
        let mut items = Vec::new();
        while let Some(c) = self.peek() {
            if c == ')' || c == '|' {
                break;
            }
            let atom = self.parse_atom()?;
            items.push(self.parse_quantifier(atom)?);
        }
        Ok(RegexNode::Seq(items))
    }

    fn parse_atom(&mut self) -> Result<RegexNode, String> {
        let c = self
            .peek()
            .ok_or_else(|| "Unexpected end of regex".to_string())?;
        self.pos += 1;
        match c {
            '^' => Ok(RegexNode::AnchorStart),
            '$' => Ok(RegexNode::AnchorEnd),
            '.' => Ok(RegexNode::Atom(CharMatcher::Any)),
            '(' => {
                let index = if self.pos + 1 < self.chars.len()
                    && self.chars[self.pos] == '?'
                    && self.chars[self.pos + 1] == ':'
                {
                    self.pos += 2;
                    None
                } else {
                    self.groups += 1;
                    Some(self.groups)
                };
                let inner = self.parse_alt()?;
                if self.peek() != Some(')') {
                    return Err("Unclosed group '(' in regex".to_string());
                }
                self.pos += 1;
                Ok(RegexNode::Group {
                    index,
                    node: Box::new(inner),
                })
            }
            '[' => self.parse_class(),
            '\\' => self.parse_escape(),
            '*' | '+' | '?' => Err(format!("Unexpected quantifier '{}'", c)),
            other => Ok(RegexNode::Atom(CharMatcher::Literal(other))),
        }
    }

    fn parse_escape(&mut self) -> Result<RegexNode, String> {
        let c = self
            .peek()
            .ok_or_else(|| "Trailing backslash in regex".to_string())?;
        self.pos += 1;
        let m = match c {
            'd' => CharMatcher::Digit(false),
            'D' => CharMatcher::Digit(true),
            'w' => CharMatcher::Word(false),
            'W' => CharMatcher::Word(true),
            's' => CharMatcher::Space(false),
            'S' => CharMatcher::Space(true),
            'n' => CharMatcher::Literal('\n'),
            'r' => CharMatcher::Literal('\r'),
            't' => CharMatcher::Literal('\t'),
            other => CharMatcher::Literal(other),
        };
        Ok(RegexNode::Atom(m))
    }

    fn parse_class(&mut self) -> Result<RegexNode, String> {
        let mut negated = false;
        if self.peek() == Some('^') {
            negated = true;
            self.pos += 1;
        }
        let mut items = Vec::new();
        let mut first = true;
        while let Some(c) = self.peek() {
            if c == ']' && !first {
                self.pos += 1;
                return Ok(RegexNode::Atom(CharMatcher::Class { negated, items }));
            }
            first = false;
            self.pos += 1;
            if c == '\\' {
                let esc = self
                    .peek()
                    .ok_or_else(|| "Unterminated escape in [...]".to_string())?;
                self.pos += 1;
                let item = match esc {
                    'd' => ClassItem::Digit(false),
                    'D' => ClassItem::Digit(true),
                    'w' => ClassItem::Word(false),
                    'W' => ClassItem::Word(true),
                    's' => ClassItem::Space(false),
                    'S' => ClassItem::Space(true),
                    'n' => ClassItem::Single('\n'),
                    'r' => ClassItem::Single('\r'),
                    't' => ClassItem::Single('\t'),
                    other => ClassItem::Single(other),
                };
                items.push(item);
            } else if self.peek() == Some('-')
                && self.pos + 1 < self.chars.len()
                && self.chars[self.pos + 1] != ']'
            {
                self.pos += 1; // '-'
                let end = self.chars[self.pos];
                self.pos += 1;
                items.push(ClassItem::Range(c, end));
            } else {
                items.push(ClassItem::Single(c));
            }
        }
        Err("Unclosed character class '[' in regex".to_string())
    }

    fn parse_quantifier(&mut self, node: RegexNode) -> Result<RegexNode, String> {
        let (min, max) = match self.peek() {
            Some('*') => {
                self.pos += 1;
                (0, None)
            }
            Some('+') => {
                self.pos += 1;
                (1, None)
            }
            Some('?') => {
                self.pos += 1;
                (0, Some(1))
            }
            Some('{') => {
                let save = self.pos;
                self.pos += 1;
                if let Some((a, b)) = self.try_parse_braces() {
                    (a, b)
                } else {
                    self.pos = save;
                    return Ok(node);
                }
            }
            _ => return Ok(node),
        };
        let lazy = if self.peek() == Some('?') {
            self.pos += 1;
            true
        } else {
            false
        };
        Ok(RegexNode::Repeat {
            node: Box::new(node),
            min,
            max,
            lazy,
        })
    }

    fn try_parse_braces(&mut self) -> Option<(usize, Option<usize>)> {
        let mut s1 = String::new();
        while let Some(c) = self.peek() {
            if c.is_ascii_digit() {
                s1.push(c);
                self.pos += 1;
            } else {
                break;
            }
        }
        if s1.is_empty() {
            return None;
        }
        let min: usize = s1.parse().ok()?;
        match self.peek() {
            Some('}') => {
                self.pos += 1;
                Some((min, Some(min)))
            }
            Some(',') => {
                self.pos += 1;
                let mut s2 = String::new();
                while let Some(c) = self.peek() {
                    if c.is_ascii_digit() {
                        s2.push(c);
                        self.pos += 1;
                    } else {
                        break;
                    }
                }
                if self.peek() != Some('}') {
                    return None;
                }
                self.pos += 1;
                if s2.is_empty() {
                    Some((min, None))
                } else {
                    Some((min, Some(s2.parse().ok()?)))
                }
            }
            _ => None,
        }
    }
}

pub struct SimpleRegex {
    root: RegexNode,
    groups: usize,
}

impl SimpleRegex {
    pub fn compile(pat: &str) -> Result<Self, String> {
        let mut p = RegexParser::new(pat);
        let root = p.parse_alt()?;
        if p.pos != p.chars.len() {
            return Err(format!("Unexpected token '{}' in regex", p.chars[p.pos]));
        }
        Ok(Self {
            root,
            groups: p.groups,
        })
    }

    pub fn search(&self, text: &str) -> Option<Vec<Option<String>>> {
        let chars: Vec<char> = text.chars().collect();
        for start in 0..=chars.len() {
            let mut caps: Vec<Option<(usize, usize)>> = vec![None; self.groups + 1];
            let mut budget = 50_000usize;
            if let Some(end) = self.match_node(&self.root, &chars, start, &mut caps, &mut budget) {
                caps[0] = Some((start, end));
                let out = caps
                    .into_iter()
                    .map(|opt| opt.map(|(a, b)| chars[a..b].iter().collect()))
                    .collect();
                return Some(out);
            }
        }
        None
    }

    fn match_node(
        &self,
        node: &RegexNode,
        chars: &[char],
        pos: usize,
        caps: &mut Vec<Option<(usize, usize)>>,
        budget: &mut usize,
    ) -> Option<usize> {
        if *budget == 0 {
            return None;
        }
        *budget -= 1;
        match node {
            RegexNode::AnchorStart => {
                if pos == 0 || chars.get(pos.wrapping_sub(1)) == Some(&'\n') {
                    Some(pos)
                } else {
                    None
                }
            }
            RegexNode::AnchorEnd => {
                if pos == chars.len() || chars.get(pos) == Some(&'\n') {
                    Some(pos)
                } else {
                    None
                }
            }
            RegexNode::Atom(m) => {
                if pos < chars.len() && m.matches(chars[pos]) {
                    Some(pos + 1)
                } else {
                    None
                }
            }
            RegexNode::Alt(branches) => {
                for b in branches {
                    let mut saved = caps.clone();
                    if let Some(end) = self.match_node(b, chars, pos, &mut saved, budget) {
                        *caps = saved;
                        return Some(end);
                    }
                }
                None
            }
            RegexNode::Group { index, node } => {
                let end = self.match_node(node, chars, pos, caps, budget)?;
                if let Some(idx) = index {
                    caps[*idx] = Some((pos, end));
                }
                Some(end)
            }
            RegexNode::Seq(items) => self.match_seq(items, 0, chars, pos, caps, budget),
            RegexNode::Repeat {
                node,
                min,
                max,
                lazy,
            } => {
                let rest: &[RegexNode] = &[];
                self.match_repeat(node, *min, *max, *lazy, rest, chars, pos, caps, budget)
            }
        }
    }

    fn match_seq(
        &self,
        items: &[RegexNode],
        idx: usize,
        chars: &[char],
        pos: usize,
        caps: &mut Vec<Option<(usize, usize)>>,
        budget: &mut usize,
    ) -> Option<usize> {
        if idx >= items.len() {
            return Some(pos);
        }
        if *budget == 0 {
            return None;
        }
        if let RegexNode::Repeat {
            node,
            min,
            max,
            lazy,
        } = &items[idx]
        {
            return self.match_repeat(
                node,
                *min,
                *max,
                *lazy,
                &items[idx + 1..],
                chars,
                pos,
                caps,
                budget,
            );
        }
        if let RegexNode::Alt(branches) = &items[idx] {
            for b in branches {
                let mut saved = caps.clone();
                if let Some(mid) = self.match_node(b, chars, pos, &mut saved, budget) {
                    if let Some(end) =
                        self.match_seq(items, idx + 1, chars, mid, &mut saved, budget)
                    {
                        *caps = saved;
                        return Some(end);
                    }
                }
            }
            return None;
        }
        let mid = self.match_node(&items[idx], chars, pos, caps, budget)?;
        self.match_seq(items, idx + 1, chars, mid, caps, budget)
    }

    #[allow(clippy::too_many_arguments)]
    fn match_repeat(
        &self,
        node: &RegexNode,
        min: usize,
        max: Option<usize>,
        lazy: bool,
        rest: &[RegexNode],
        chars: &[char],
        pos: usize,
        caps: &mut Vec<Option<(usize, usize)>>,
        budget: &mut usize,
    ) -> Option<usize> {
        type Span = Option<(usize, usize)>;
        type CaptureState = (usize, Vec<Span>);
        let mut positions: Vec<CaptureState> = vec![(pos, caps.clone())];
        let mut cur_pos = pos;
        let mut cur_caps = caps.clone();
        let limit = max.unwrap_or(chars.len() - pos + 1);
        for _ in 0..limit {
            let mut next_caps = cur_caps.clone();
            if let Some(next_pos) = self.match_node(node, chars, cur_pos, &mut next_caps, budget) {
                if next_pos == cur_pos {
                    break;
                }
                cur_pos = next_pos;
                cur_caps = next_caps;
                positions.push((cur_pos, cur_caps.clone()));
            } else {
                break;
            }
        }
        if positions.len() - 1 < min {
            return None;
        }
        let range: Vec<usize> = if lazy {
            (min..positions.len()).collect()
        } else {
            (min..positions.len()).rev().collect()
        };
        for k in range {
            let (p, mut c) = positions[k].clone();
            if let Some(end) = self.match_seq(rest, 0, chars, p, &mut c, budget) {
                *caps = c;
                return Some(end);
            }
        }
        None
    }
}

pub fn validate_metric_regex(pattern: &str) -> Result<SimpleRegex, BenchError> {
    SimpleRegex::compile(pattern)
        .map_err(|e| BenchError::Config(format!("Invalid --metric-regex '{}': {}", pattern, e)))
}

fn extract_metric(re: &SimpleRegex, stdout: &str) -> Result<f64, BenchError> {
    let caps = re.search(stdout).ok_or_else(|| {
        BenchError::Command("--metric-regex did not match command stdout.".to_string())
    })?;
    let raw = caps
        .get(1)
        .and_then(|o| o.as_deref())
        .or_else(|| caps.first().and_then(|o| o.as_deref()))
        .ok_or_else(|| {
            BenchError::Command("--metric-regex produced an empty match.".to_string())
        })?;
    let val: f64 = raw.trim().parse().map_err(|_| {
        BenchError::Command(format!(
            "--metric-regex matched '{}' which is not a valid finite number.",
            raw
        ))
    })?;
    if !val.is_finite() {
        return Err(BenchError::Command(format!(
            "--metric-regex matched non-finite value '{}'.",
            raw
        )));
    }
    Ok(val)
}

// ---------------------------------------------------------------------------
// Subprocess spawning, timeout enforcement, and stream draining
// ---------------------------------------------------------------------------

fn spawn_shell(command: &str, cwd: Option<&str>, has_stdin: bool, capture_stdout: bool) -> Command {
    #[cfg(windows)]
    let mut cmd = {
        let mut c = Command::new("cmd");
        c.arg("/S").arg("/C").raw_arg(format!("\"{}\"", command));
        c
    };
    #[cfg(not(windows))]
    let mut cmd = {
        let mut c = Command::new("sh");
        c.arg("-c").arg(command);
        c
    };
    if let Some(dir) = cwd {
        cmd.current_dir(dir);
    }
    cmd.stdin(if has_stdin {
        Stdio::piped()
    } else {
        Stdio::null()
    });
    cmd.stdout(if capture_stdout {
        Stdio::piped()
    } else {
        Stdio::null()
    });
    cmd.stderr(Stdio::piped());

    #[cfg(unix)]
    unsafe {
        cmd.pre_exec(|| {
            setpgid(0, 0);
            Ok(())
        });
    }

    cmd
}

fn kill_process_tree(pid: u32) {
    #[cfg(unix)]
    unsafe {
        let _ = kill(-(pid as i32), 9);
        let _ = kill(pid as i32, 9);
    }
    #[cfg(windows)]
    {
        let _ = Command::new("taskkill")
            .args(["/F", "/T", "/PID", &pid.to_string()])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
    }
}

fn read_capped(mut stream: impl Read, cap: usize) -> String {
    let mut buf = Vec::new();
    let mut chunk = [0u8; 4096];
    loop {
        match stream.read(&mut chunk) {
            Ok(0) => break,
            Ok(n) => {
                if buf.len() < cap {
                    let take = (cap - buf.len()).min(n);
                    buf.extend_from_slice(&chunk[..take]);
                }
            }
            Err(_) => break,
        }
    }
    String::from_utf8_lossy(&buf).to_string()
}

fn run_shell_once(
    command: &str,
    cwd: Option<&str>,
    timeout_s: Option<f64>,
    stdin_bytes: Option<&[u8]>,
    capture_stdout: bool,
) -> Result<(i32, f64, String, String), BenchError> {
    if let Some(t) = timeout_s {
        if !t.is_finite() || t <= 0.0 {
            return Err(BenchError::Config(
                "--timeout must be a positive finite number.".to_string(),
            ));
        }
    }

    let mut cmd = spawn_shell(command, cwd, stdin_bytes.is_some(), capture_stdout);
    let start = Instant::now();
    let mut child = cmd.spawn().map_err(|e| {
        BenchError::Command(format!("Failed to spawn command '{}': {}", command, e))
    })?;
    let pid = child.id();

    let stdin_handle = if let (Some(bytes), Some(mut stdin)) = (stdin_bytes, child.stdin.take()) {
        let data = bytes.to_vec();
        Some(thread::spawn(move || {
            let _ = stdin.write_all(&data);
        }))
    } else {
        None
    };

    let stdout_handle = child
        .stdout
        .take()
        .map(|out| thread::spawn(move || read_capped(out, 1_048_576)));
    let stderr_handle = child
        .stderr
        .take()
        .map(|err| thread::spawn(move || read_capped(err, 2000)));

    let status = if let Some(limit_s) = timeout_s {
        let (tx, rx) = mpsc::channel();
        let waiter = thread::spawn(move || {
            let res = child.wait();
            let _ = tx.send(res);
        });
        match rx.recv_timeout(Duration::from_secs_f64(limit_s)) {
            Ok(Ok(st)) => {
                let _ = waiter.join();
                st
            }
            Ok(Err(e)) => {
                let _ = waiter.join();
                return Err(BenchError::Command(format!("Wait failed: {}", e)));
            }
            Err(_) => {
                kill_process_tree(pid);
                let _ = waiter.join();
                if let Some(h) = stdin_handle {
                    let _ = h.join();
                }
                if let Some(h) = stdout_handle {
                    let _ = h.join();
                }
                if let Some(h) = stderr_handle {
                    let _ = h.join();
                }
                return Err(BenchError::Command(format!(
                    "Command timed out after {}s: {}",
                    limit_s, command
                )));
            }
        }
    } else {
        child
            .wait()
            .map_err(|e| BenchError::Command(format!("Wait failed: {}", e)))?
    };

    let wall_ms = start.elapsed().as_secs_f64() * 1000.0;
    if let Some(h) = stdin_handle {
        let _ = h.join();
    }
    let stdout = stdout_handle
        .and_then(|h| h.join().ok())
        .unwrap_or_default();
    let stderr = stderr_handle
        .and_then(|h| h.join().ok())
        .unwrap_or_default();

    Ok((status.code().unwrap_or(1), wall_ms, stdout, stderr))
}

pub fn run_setup_command(
    setup: &str,
    cwd: &Path,
    timeout_s: Option<f64>,
) -> Result<(), BenchError> {
    let cwd_str = cwd.to_string_lossy().to_string();
    let (rc, _, _, stderr) = run_shell_once(setup, Some(&cwd_str), timeout_s, None, false)?;
    if rc != 0 {
        let tail = stderr.trim();
        let detail = if tail.is_empty() {
            String::new()
        } else {
            format!(" — {}", tail)
        };
        return Err(BenchError::Command(format!(
            "Setup command failed (exit {}) in {}{}",
            rc,
            cwd.display(),
            detail
        )));
    }
    Ok(())
}

pub fn execute_single_sample(
    command: &str,
    opts: &RunOptions,
    compiled_regex: Option<&SimpleRegex>,
    is_warmup: bool,
    warned_size: &mut bool,
) -> Result<SampleRecord, BenchError> {
    if let Some(prep) = opts.prepare.as_deref() {
        let (rc, _, _, stderr) =
            run_shell_once(prep, opts.cwd.as_deref(), opts.timeout_s, None, false)?;
        if rc != 0 {
            let tail = stderr.trim();
            let detail = if tail.is_empty() {
                String::new()
            } else {
                format!(" — {}", tail)
            };
            return Err(BenchError::Command(format!(
                "Prepare command failed (exit {}): {}{}",
                rc, prep, detail
            )));
        }
    }

    let capture_stdout = !is_warmup && compiled_regex.is_some();
    let (rc, wall_ms, stdout, stderr) = run_shell_once(
        command,
        opts.cwd.as_deref(),
        opts.timeout_s,
        opts.stdin_bytes.as_deref(),
        capture_stdout,
    )?;

    if rc != 0 && !opts.ignore_failure {
        let tail = stderr.trim();
        let detail = if tail.is_empty() {
            String::new()
        } else {
            format!(" — {}", tail)
        };
        return Err(BenchError::Command(format!(
            "Command exited with status {}: {}{}",
            rc, command, detail
        )));
    }

    let custom_metric = if let (false, Some(re)) = (is_warmup, compiled_regex) {
        Some(extract_metric(re, &stdout)?)
    } else {
        None
    };

    let tracked_size_bytes = if is_warmup {
        None
    } else if let Some(p) = opts.track_size.as_deref() {
        let path = Path::new(p);
        let resolved = if path.is_absolute() {
            path.to_path_buf()
        } else if let Some(cwd) = opts.cwd.as_deref() {
            Path::new(cwd).join(path)
        } else {
            path.to_path_buf()
        };
        match fs::metadata(&resolved) {
            Ok(m) if m.is_file() => Some(m.len()),
            Ok(_) => {
                if !*warned_size {
                    eprintln!(
                        "benchy warning: --track-size path '{}' is not a regular file.",
                        resolved.display()
                    );
                    *warned_size = true;
                }
                None
            }
            Err(_) => {
                if !*warned_size {
                    eprintln!(
                        "benchy warning: --track-size path '{}' does not exist.",
                        resolved.display()
                    );
                    *warned_size = true;
                }
                None
            }
        }
    } else {
        None
    };

    Ok(SampleRecord {
        wall_ms,
        exit_code: rc,
        custom_metric,
        tracked_size_bytes,
    })
}

fn student_t_critical(df: usize) -> f64 {
    match df {
        0 | 1 => 12.706,
        2 => 4.303,
        3 => 3.182,
        4 => 2.776,
        5 => 2.571,
        6 => 2.447,
        7 => 2.365,
        8 => 2.306,
        9 => 2.262,
        10 => 2.228,
        11..=15 => 2.131,
        16..=20 => 2.086,
        21..=30 => 2.042,
        31..=60 => 2.000,
        _ => 1.96,
    }
}

fn relative_ci_halfwidth_pct(samples: &[f64]) -> f64 {
    let n = samples.len();
    if n < 5 {
        return 100.0;
    }
    let avg = mean(samples);
    if avg <= 1e-12 {
        return 0.0;
    }
    let sd = sample_variance(samples, avg).sqrt();
    let t_crit = student_t_critical(n - 1);
    (t_crit * (sd / (n as f64).sqrt()) / avg) * 100.0
}

pub fn build_result(
    label: &str,
    command: &str,
    records: &[SampleRecord],
    opts: &RunOptions,
) -> BenchmarkResult {
    let raw_vals: Vec<f64> = records.iter().map(|r| r.wall_ms).collect();
    let stats = summarize(&raw_vals);
    let samples_ms: Vec<f64> = raw_vals.iter().map(|&v| round_half_away(v, 4)).collect();
    let failed = records.iter().filter(|r| r.exit_code != 0).count();
    let tracked_size_bytes = records.iter().rev().find_map(|r| r.tracked_size_bytes);

    let raw_mean = mean(&raw_vals);
    let (ops_per_sec, ns_per_op) = match opts.ops {
        Some(ops) if ops > 0 && raw_mean > 1e-12 => {
            let ops_f = ops as f64;
            let per_sec = round_half_away(ops_f / (raw_mean / 1000.0), 2);
            let ns_op = round_half_away((raw_mean * 1e6) / ops_f, 2);
            (Some(per_sec), Some(ns_op))
        }
        _ => (None, None),
    };

    let custom_vals: Vec<f64> = records.iter().filter_map(|r| r.custom_metric).collect();
    let custom_metric_stats = if custom_vals.is_empty() {
        None
    } else {
        Some(summarize(&custom_vals))
    };

    BenchmarkResult {
        label: label.to_string(),
        command: command.to_string(),
        stats,
        samples_ms,
        user_mean_ms: None,
        sys_mean_ms: None,
        peak_rss_kb: None,
        ops_per_sec,
        ns_per_op,
        custom_metric_stats,
        tracked_size_bytes,
        failed_runs: failed,
        environment: environment_info(),
    }
}

pub fn run_benchmark(
    label: &str,
    command: &str,
    opts: &RunOptions,
) -> Result<BenchmarkResult, BenchError> {
    let compiled_re = match opts.metric_regex.as_deref() {
        Some(pat) => Some(validate_metric_regex(pat)?),
        None => None,
    };
    let mut warned_size = false;
    for _ in 0..opts.warmup {
        let _ = execute_single_sample(command, opts, compiled_re.as_ref(), true, &mut warned_size)?;
    }
    let target = opts.runs.max(1);
    let limit = if opts.auto {
        target.max(opts.max_runs)
    } else {
        target
    };
    let mut records = Vec::with_capacity(target);
    for _ in 0..limit {
        records.push(execute_single_sample(
            command,
            opts,
            compiled_re.as_ref(),
            false,
            &mut warned_size,
        )?);
        if opts.auto && records.len() >= target.max(5) {
            let vals: Vec<f64> = records.iter().map(|r| r.wall_ms).collect();
            if relative_ci_halfwidth_pct(&vals) <= opts.target_ci_pct {
                break;
            }
        }
    }
    Ok(build_result(label, command, &records, opts))
}

pub fn run_interleaved(
    entries: &[(String, String, RunOptions)],
    runs: usize,
    warmup: usize,
    auto: bool,
    max_runs: usize,
    target_ci_pct: f64,
) -> Result<(Vec<BenchmarkResult>, usize), BenchError> {
    let mut compiled: Vec<Option<SimpleRegex>> = Vec::with_capacity(entries.len());
    for (_, _, opts) in entries {
        match opts.metric_regex.as_deref() {
            Some(pat) => compiled.push(Some(validate_metric_regex(pat)?)),
            None => compiled.push(None),
        }
    }
    let mut warned_size = vec![false; entries.len()];

    for _ in 0..warmup {
        for (idx, (_, cmd, opts)) in entries.iter().enumerate() {
            let _ = execute_single_sample(
                cmd,
                opts,
                compiled[idx].as_ref(),
                true,
                &mut warned_size[idx],
            )?;
        }
    }
    let mut per_entry: Vec<Vec<SampleRecord>> = vec![Vec::new(); entries.len()];
    let mut total = 0usize;
    let target = runs.max(1);
    let limit = if auto { target.max(max_runs) } else { target };
    for i in 0..limit {
        for (idx, (_, cmd, opts)) in entries.iter().enumerate() {
            let rec = execute_single_sample(
                cmd,
                opts,
                compiled[idx].as_ref(),
                false,
                &mut warned_size[idx],
            )?;
            per_entry[idx].push(rec);
            total += 1;
        }
        if auto && (i + 1) >= target.max(5) {
            let stable = per_entry.iter().all(|recs| {
                let vals: Vec<f64> = recs.iter().map(|r| r.wall_ms).collect();
                relative_ci_halfwidth_pct(&vals) <= target_ci_pct
            });
            if stable {
                break;
            }
        }
    }
    let results = entries
        .iter()
        .enumerate()
        .map(|(idx, (label, cmd, opts))| build_result(label, cmd, &per_entry[idx], opts))
        .collect();
    Ok((results, total))
}
