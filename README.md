# benchy

[![CI](https://github.com/HauLTCE/benchy/actions/workflows/ci.yml/badge.svg)](https://github.com/HauLTCE/benchy/actions/workflows/ci.yml)
[![Quality & Coverage](https://github.com/HauLTCE/benchy/actions/workflows/quality.yml/badge.svg)](https://github.com/HauLTCE/benchy/actions/workflows/quality.yml)
[![PyPI version](https://img.shields.io/pypi/v/benchy-dev.svg)](https://pypi.org/project/benchy-dev/)
[![npm version](https://img.shields.io/npm/v/benchy-dev.svg)](https://www.npmjs.com/package/benchy-dev)
[![Crates.io](https://img.shields.io/crates/v/benchy-dev.svg)](https://crates.io/crates/benchy-dev)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Timing a refactor by hand usually means running a command twice, eyeballing two noisy numbers, and hoping a background process didn't skew the result. Comparing two branches is worse: you have to stash your uncommitted work, check out `main`, rebuild, run, switch back, and hope nothing drifted in between.

`benchy` runs interleaved A/B timings across isolated `git worktree` checkouts, applies pure-math statistical tests (Welch's t-test and Mann-Whitney U with Holm-Bonferroni correction), bisects git history to pinpoint the exact commit that slowed down your code, and gates regressions in CI—with zero external dependencies.

- **Zero runtime dependencies.** Native implementations in Python (`>= 3.11`), Node.js (`>= 18`), and Rust (`>= 1.63`) with identical CLI and `--json` contracts.
- **Isolated git worktrees.** Compares any two refs without touching your working tree, and cleans up temporary worktrees automatically on exit or failure.
- **Pure-math statistical gating.** Combines Welch's t-test, exact/asymptotic Mann-Whitney U, Holm-Bonferroni correction, Cohen's *d*, and independent memory/size gates.
- **Built for humans and CI.** Terminal leaderboards, collapsible PR Markdown (`--format pr`), machine-readable `--json`, raw CSV exports, trend sparklines, and SVG badges.

## Get started

Install `benchy` with whichever runtime you already have—zero external dependencies in every ecosystem:

```bash
# Python (3.11+)
pipx install benchy-dev
# or
pip install benchy-dev

# Node.js (18+)
npm install -g benchy-dev
# or run without installing
npx benchy-dev demo

# Rust (1.63+)
cargo install benchy-dev
```

Verify your environment and run the built-in end-to-end demo (creates a temporary git repository with a fast commit vs. a regressed commit, runs interleaved A/B timings, and prints a verdict):

```bash
benchy doctor
benchy demo
```

You can also run it directly from a local checkout:

```bash
git clone https://github.com/HauLTCE/benchy.git
cd benchy

# Python
pip install -e ./python && python -m benchy doctor

# Node.js
node node/bin/benchy.js doctor

# Rust
cargo run --manifest-path rust/Cargo.toml -- doctor
```

## What's new

Version **1.0.0** is the initial polyglot release of `benchy`:

- **Isolated `git worktree` comparison (`benchy compare`):** Interleaved A/B sampling across any two git refs with optional per-worktree `--setup` commands and guaranteed cleanup.
- **Performance git bisect (`benchy bisect`):** Binary-searches git history between a fast ref and a slow ref to pinpoint the exact regressed commit.
- **Statistical regression & speedup gates:** Pure-math Welch's t-test + exact/normal Mann-Whitney U with Holm-Bonferroni correction, plus `--expect-faster`, `--max-mem-increase`, and `--max-size-increase`.
- **Complexity sweeps & suites:** Parameterized Big-O scaling fits (`--param`, `~O(1)` through `~O(n^3)`), `--auto` CI stabilization, `--ops` throughput, `--metric-regex`, `--track-size`, `benchy suite`, and `benchy doctor`.
- **Polyglot parity:** Verified across Python, Node.js, and Rust by a shared cross-runtime conformance suite.

## Example

Compare two git branches without touching uncommitted local work:

```bash
benchy compare main HEAD --cmd "python -m myapp benchmark" --runs 15 --warmup 3
```

```text
benchy compare: main vs HEAD
  Baseline  (main): mean=18.420ms  p50=18.110ms  p95=19.240ms
  Candidate (HEAD): mean=24.890ms  p50=24.610ms  p95=26.100ms
  Delta     : mean=+35.12%  p50=+35.89%  speedup=0.740x
  Stats     : Welch p=0.000012  Mann-Whitney p=0.000041  d=4.812
  Verdict   : REGRESSION — Slowdown of +35.12% exceeds +5.0% threshold (Welch p=0.0000).
```

Pinpoint the exact commit that caused a slowdown:

```bash
benchy bisect v1.0.0 HEAD --cmd "python -m myapp benchmark"
```

Verify an optimization claim (exits `0` only if statistically >= 15% faster):

```bash
benchy compare main HEAD --cmd "python -m myapp benchmark" --expect-faster 15
```

Compare commands side-by-side without git, or detect accidental quadratic complexity across input sizes:

```bash
benchy diff --cmd "old=python v1.py" --cmd "new=python v2.py" --runs 15
benchy run --param n=100,1000,10000 --cmd "python sort.py {n}"
```

## Compatibility and advanced use

### CLI reference

Global options `-h` / `--help` print usage and `--version` prints the version. `python -m benchy` works as an alternative to `benchy` in Python.

| Command | What it does |
| --- | --- |
| `benchy run` | Benchmark a single command, save baselines/history, or run `--param` Big-O sweeps. |
| `benchy compare <ref_a> <ref_b>` | Compare two git refs in isolated worktrees using interleaved A/B sampling. |
| `benchy diff` | Compare 2 or more commands side-by-side without git (supports `label=cmd` syntax). |
| `benchy check` | Compare a live benchmark against a saved JSON baseline from `benchy run --save-baseline`. |
| `benchy bisect <good> <bad>` | Binary-search git history to pinpoint the first commit that introduced a regression. |
| `benchy suite [config]` | Run a named benchmark suite defined in `benchy.json` with optional `max_mean_ms` caps. |
| `benchy doctor` | Check system load average, CPU governor, and debug environment flags before benchmarking. |
| `benchy demo` | Run a self-contained fast-vs-regressed git demo. |

#### Common benchmark & output flags (`run`, `compare`, `diff`, `check`, `bisect`)

| Flag | Default | Description |
| --- | --- | --- |
| `--cmd CMD` | *(required)* | Shell command to benchmark (repeatable on `diff`, supports `label=cmd`). |
| `--runs N` | `10` | Number of measured iterations (`>= 1`). |
| `--warmup N` | `2` | Number of unmeasured warmup iterations (`>= 0`). |
| `--timeout SEC` | none | Per-run timeout in seconds (kills full process tree on expiry). |
| `--prepare CMD` | none | Hook command executed before each measured sample (not timed). |
| `--stdin PATH` | none | File path piped into command `stdin`. |
| `--ops N` | none | Operations per run for calculating `ops/s` and `ns/op`. |
| `--metric-regex RE` | none | Regex with a capture group extracting a custom numeric metric from `stdout`. |
| `--track-size PATH` | none | Track file size in bytes after each run. |
| `--ignore-failure` | off | Record samples even when the command exits non-zero. |
| `--auto` | off | Stop early once the 95% confidence interval stabilizes within `--target-ci`. |
| `--max-runs N` | `40` | Maximum iterations when `--auto` is enabled. |
| `--target-ci PCT` | `3.0` | Target relative 95% CI half-width percentage for `--auto`. |
| `--format FMT` | `terminal` | Output format: `terminal`, `markdown`, `pr` (collapsible `<details>`), or `json`. |
| `--json` | off | Shorthand for `--format json`. |
| `--export-csv PATH` | none | Write raw per-sample CSV (`run`, `compare`, `diff`, `check`, `suite`). |
| `--badge PATH` | none | Write standalone SVG performance badge (`run`, `compare`, `diff`, `check`). |

#### Statistical & regression gate flags (`compare`, `diff`, `check`, `bisect`)

| Flag | Default | Description |
| --- | --- | --- |
| `--threshold PCT` | `5.0` | Minimum percentage delta to flag a regression or improvement. |
| `--alpha FLOAT` | `0.05` | Significance level for Welch's t-test and Mann-Whitney U (Holm-Bonferroni adjusted). |
| `--expect-faster PCT` | none | Require a statistically significant speedup >= `PCT`% (`compare`, `diff`, `check`). |
| `--max-mem-increase PCT` | none | Fail if peak RSS grows above `PCT`%. |
| `--max-size-increase PCT` | none | Fail if `--track-size` artifact grows above `PCT`%. |

#### Subcommand-specific flags

| Command | Flag | Default | Description |
| --- | --- | --- | --- |
| `run` | `--label NAME` | `run` | Label for the benchmark entry. |
| `run` | `--param KEY=V1,V2,...` | none | Parameterized sweep substituting `{KEY}` in `--cmd` and fitting Big-O complexity. |
| `run` | `--save-baseline PATH` | none | Save benchmark result as JSON for later `benchy check` runs. |
| `run` | `--history PATH` | none | Append run summary to a JSONL file and render trend sparklines. |
| `compare`, `bisect` | `--repo PATH` | `.` | Path inside the target git repository. |
| `compare`, `bisect` | `--setup CMD` | none | One-time build/setup command executed in each worktree before timing. |
| `check` | `--baseline PATH` | *(required)* | Path to baseline JSON created by `benchy run --save-baseline`. |
| `check` | `--label NAME` | `candidate` | Label for the candidate run. |
| `suite` | `--config PATH` | `benchy.json` | Path to suite JSON config (also accepted as a positional argument). |
| `doctor` | `--strict` | off | Exit `1` when environment readiness is `UNSTABLE`. |

### Suite configuration (`benchy.json`)

Define multiple benchmarks and optional latency caps in `benchy.json`, then run `benchy suite`:

```json
{
  "benchmarks": [
    {
      "name": "parse-json",
      "cmd": "python -m myapp bench_parse",
      "runs": 15,
      "warmup": 3,
      "max_mean_ms": 25.0
    },
    {
      "name": "render-html",
      "cmd": "python -m myapp bench_render",
      "runs": 10,
      "warmup": 2,
      "max_mean_ms": 12.0
    }
  ]
}
```

### Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Pass, verified improvement, statistically inconclusive, or `benchy demo` completion. |
| `1` | Regression, failed `--expect-faster`, memory/size gate failure, benchmarked command failure, or `doctor --strict` non-READY. |
| `2` | CLI usage error, invalid flag/value, invalid git ref, or missing/corrupt config or baseline file. |

### Agent guide

See [AGENTS.md](AGENTS.md) for the exact command grammar, `--json` schemas, and recommended verification loops for AI coding agents.

### Running tests

```bash
# Python
PYTHONPATH=python python -m unittest discover -s python/tests -v

# Node.js
cd node && npm run check && npm test

# Rust
cd rust && cargo test

# Cross-runtime conformance (Python + Node.js + Rust)
python3 conformance/run_conformance.py --require-all
```

## Keep the next update rolling

If `benchy` saved you from shipping a silent regression or chasing noisy CI numbers, you can support ongoing maintenance at <https://paypal.me/HauLTCE>.

## License

MIT License — see [LICENSE](LICENSE) for details.
