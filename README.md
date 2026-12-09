# benchy

[![CI](https://github.com/HauLTCE/benchy/actions/workflows/ci.yml/badge.svg)](https://github.com/HauLTCE/benchy/actions/workflows/ci.yml)
[![Quality & Coverage](https://github.com/HauLTCE/benchy/actions/workflows/quality.yml/badge.svg)](https://github.com/HauLTCE/benchy/actions/workflows/quality.yml)
[![PyPI version](https://img.shields.io/pypi/v/benchy-dev.svg)](https://pypi.org/project/benchy-dev/)
[![npm version](https://img.shields.io/npm/v/benchy-dev.svg)](https://www.npmjs.com/package/benchy-dev)
[![Crates.io](https://img.shields.io/crates/v/benchy-dev.svg)](https://crates.io/crates/benchy-dev)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

`benchy` is a zero-dependency micro-benchmark CLI, isolated git worktree comparator, performance bisector, and statistical CI regression gate. It ships with native zero-dependency implementations in **Python**, **Node.js**, and **Rust** under the same package name (`benchy-dev`) and CLI (`benchy`), so both developers and AI coding agents can verify speedups and catch slowdowns in seconds without setup friction.

## Get started

Install `benchy` with whichever runtime you already have—zero external dependencies in every ecosystem:

```bash
# Python (3.11+)
pipx install benchy-dev

# Node.js (18+)
npx benchy-dev demo
npm i -g benchy-dev

# Rust (1.63+)
cargo install benchy-dev
```

Run the built-in demo to see `benchy` create a temporary git repository with a fast commit vs. a regressed commit, run interleaved A/B timings, and return a statistical verdict (exits `0` on demo completion):

```bash
benchy demo
```

## What's new

- **v1.0.0** — Initial polyglot release with identical CLI and `--json` contracts across Python, Node.js, and Rust:
  - Isolated `git worktree` commit comparison (`benchy compare`) with interleaved A/B sampling and guaranteed cleanup.
  - Performance `git bisect` (`benchy bisect`) to pinpoint the exact commit that introduced a slowdown.
  - Pure-math Welch's t-test and Mann-Whitney U gating with Holm-Bonferroni correction, plus `--expect-faster` to verify optimization claims.
  - Parameterized complexity sweeps (`--param`), `--auto` CI stabilization, `--ops` throughput, `--metric-regex`, `--track-size`, `benchy suite`, `benchy doctor`, PR-ready Markdown (`--format pr`), CSV export, trend sparklines, and SVG badges.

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

Pinpoint the exact commit that caused a regression:

```bash
benchy bisect v1.0.0 HEAD --cmd "python -m myapp benchmark"
```

Verify an optimization claim (exits `0` only if statistically >= 15% faster):

```bash
benchy compare main HEAD --cmd "python -m myapp benchmark" --expect-faster 15
```

Detect accidental quadratic complexity across input sizes:

```bash
benchy run --param n=100,1000,10000 --cmd "python sort.py {n}"
```

## Compatibility and advanced use

- **Runtimes:** Python `>= 3.11`, Node.js `>= 18`, Rust `>= 1.63` (zero external runtime dependencies in all three).
- **Exit codes:** `0` = pass / improvement / inconclusive (and `demo` completion), `1` = regression / failed `--expect-faster` / benchmarked command failed / `doctor --strict` non-READY, `2` = CLI usage, git, or config error.
- **CI & PR reporting:** Use `--json` for agents and scripts, `--format pr >> "$GITHUB_STEP_SUMMARY"` for collapsible GitHub Actions step summaries and PR comment tables, `--export-csv samples.csv` for raw data, and `--badge perf.svg` for standalone SVG badges.
- **Baselines & suites:** Save a baseline with `benchy run --cmd "..." --save-baseline base.json` and gate later with `benchy check --baseline base.json --cmd "..."`, or define multiple named benchmarks in `benchy.json` and run `benchy suite`.
- **Preflight diagnostics:** Run `benchy doctor` (or `benchy doctor --strict` in CI) to check system load average, CPU governor, and debug environment flags before trusting benchmark numbers.
- **AI coding agents:** See [AGENTS.md](AGENTS.md) for the exact command grammar, JSON schema, and recommended verification loops.

## Keep the next update rolling

If `benchy` saved you from shipping a silent regression or chasing noisy CI numbers, you can support ongoing maintenance here:

[Donate via PayPal](https://paypal.me/HauLTCE)

## License

MIT License — see [LICENSE](LICENSE) for details.
