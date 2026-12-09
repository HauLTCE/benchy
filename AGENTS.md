# AGENTS.md — Using `benchy` in AI Coding Agent Loops

`benchy` is designed for deterministic, machine-readable performance verification in automated agent loops with identical CLI and `--json` contracts across Python, Node.js, and Rust.

## When to Invoke `benchy`

1. **Before claiming an optimization worked:**
   ```bash
   benchy compare main HEAD --cmd "<bench-cmd>" --expect-faster 10 --json
   ```
   Trust the optimization only when exit code is `0` and `comparison.verdict == "IMPROVEMENT"`.

2. **Before opening a PR on performance-sensitive code:**
   ```bash
   benchy compare main HEAD --cmd "<bench-cmd>" --threshold 5 --json
   ```
   Exit `1` indicates a statistically significant regression under Holm-Bonferroni correction (`min(welch_p, mann_whitney_p) < alpha / 2` or both `< alpha`), or a memory/size gate violation.

3. **When checking against a saved baseline or running a suite:**
   ```bash
   benchy run --cmd "<bench-cmd>" --save-baseline base.json --json
   benchy check --baseline base.json --cmd "<bench-cmd>" --json
   benchy suite benchy.json --json
   ```

4. **When hunting which commit introduced a slowdown:**
   ```bash
   benchy bisect <good-ref> <bad-ref> --cmd "<bench-cmd>" --json
   ```
   Read `first_bad_commit`, `first_bad_subject`, and `steps` directly from JSON.

5. **When checking algorithmic scaling:**
   ```bash
   benchy run --param n=100,1000,10000 --cmd "<cmd with {n}>" --json
   ```
   Inspect `complexity` (`~O(1)`, `~O(log n)`, `~O(n)`, `~O(n log n)`, `~O(n^2)`, `~O(n^3)`) and `r_squared`.

## Exit Code Contract

| Code | Meaning |
| :--- | :--- |
| `0` | Pass, verified improvement, statistically inconclusive, or `benchy demo` completion |
| `1` | Statistically significant regression, failed `--expect-faster`, memory/size gate failure, benchmarked command failure, or `benchy doctor --strict` non-READY |
| `2` | CLI usage error, invalid flag/value, invalid git ref, or missing/corrupt config, baseline, or output file |

## Key JSON Schemas (`--json`)

- `stats`: `count`, `min_ms`, `max_ms`, `mean_ms`, `stddev_ms`, `p50_ms`, `p95_ms`, `p99_ms`, `mad_ms`, `cv_pct`, `outlier_indices`, `bimodal`, `noisy`
- `run` (and `baseline`/`candidate` entries): `mode` (`"run"`), `label`, `command`, `git_sha`, `stats`, `samples_ms`, `user_mean_ms`, `sys_mean_ms`, `peak_rss_kb`, `ops_per_sec`, `ns_per_op`, `custom_metric_stats`, `tracked_size_bytes`, `failed_runs`, `environment` (`os`, `arch`, `cpu_count`, `runtime`)
- `comparison`: `baseline_mean_ms`, `candidate_mean_ms`, `baseline_p50_ms`, `candidate_p50_ms`, `delta_pct`, `p50_delta_pct`, `speedup`, `welch_t`, `welch_p`, `mann_whitney_u`, `mann_whitney_p`, `effect_size_d`, `significant`, `verdict`, `reason`, `mem_delta_pct`, `size_delta_pct`
- `compare` / `demo` / `check`: `mode`, `command`, `refs`, `shas`, `baseline`, `candidate`, `comparison`, `interleaved_samples`
- `diff`: `mode` (`"diff"`), `entries`, `comparison`, `comparisons` (when 3+ `--cmd` entries), `interleaved_samples`
- `bisect`: `mode` (`"bisect"`), `good_ref`, `bad_ref`, `commits_scanned`, `steps_count`, `steps`, `first_bad_commit`, `first_bad_short`, `first_bad_subject`, `comparison`
- `suite`: `mode` (`"suite"`), `passed`, `benchmarks` (array of `{name, verdict, max_mean_ms, result}`)
- `doctor`: `mode` (`"doctor"`), `readiness`, `os`, `arch`, `cpu_count`, `checks`
