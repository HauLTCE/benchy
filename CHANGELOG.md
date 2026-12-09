# Changelog

## 1.0.0 — 2026-12-09

- Initial polyglot release (`benchy-dev`) across **Python 3.11+**, **Node.js 18+**, and **Rust 1.63+** with zero external runtime dependencies.
- Added `run`, `compare`, `diff`, `check`, `bisect`, `suite`, `doctor`, and `demo` subcommands.
- Added pure-math Welch's t-test, Mann-Whitney U test, outlier/bimodality diagnosis, and `--param` complexity estimation.
- Added isolated `git worktree` checkout with guaranteed cleanup, interleaved A/B sampling, `--expect-faster`, `--ops`, `--metric-regex`, `--track-size`, `--auto`, `--format pr`, `--export-csv`, `--badge`, and `.benchy/history.jsonl` sparklines.
- Added cross-language conformance test suite and gated CI / Quality / Publish GitHub Actions workflows.
