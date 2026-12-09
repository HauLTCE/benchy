import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { mean, roundHalfAway, sampleVariance, summarize } from "./stats.js";

const STDERR_SNIPPET_LIMIT = 2000;
const MAX_BUFFER_BYTES = 64 * 1024 * 1024;

const T_CRIT_95 = {
  1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571,
  6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228,
  11: 2.201, 12: 2.179, 13: 2.160, 14: 2.145, 15: 2.131,
  16: 2.120, 17: 2.110, 18: 2.101, 19: 2.093, 20: 2.086,
  21: 2.080, 22: 2.074, 23: 2.069, 24: 2.064, 25: 2.060,
  26: 2.056, 27: 2.052, 28: 2.048, 29: 2.045, 30: 2.042,
};

function tCritical95(df) {
  if (df <= 0) return 12.706;
  if (T_CRIT_95[df] !== undefined) return T_CRIT_95[df];
  if (df <= 60) return 2.042 - ((df - 30) * (2.042 - 2.0)) / 30;
  if (df <= 120) return 2.0 - ((df - 60) * (2.0 - 1.98)) / 60;
  return 1.96;
}

export class BenchmarkCommandError extends Error {
  constructor(message, exitCode = 1) {
    super(message);
    this.exitCode = exitCode;
  }
}

export function normalizeOs(raw) {
  const low = String(raw).toLowerCase();
  if (low === "darwin" || low === "macos") return "macos";
  if (low === "win32" || low === "windows") return "windows";
  if (low === "linux") return "linux";
  return low;
}

export function normalizeArch(raw) {
  const low = String(raw).toLowerCase();
  if (low === "x64" || low === "amd64" || low === "x86_64") return "x86_64";
  if (low === "arm64" || low === "aarch64") return "aarch64";
  return low;
}

export function getEnvironmentInfo() {
  const cpuCount =
    (typeof os.availableParallelism === "function" ? os.availableParallelism() : 0) ||
    os.cpus().length ||
    1;
  return {
    os: normalizeOs(os.platform()),
    arch: normalizeArch(os.arch()),
    cpu_count: cpuCount,
    runtime: `node-${process.version}`,
  };
}

export function runShell(command, opts, captureStdout, role = "Command") {
  if (opts.timeoutS !== null && opts.timeoutS !== undefined) {
    if (!Number.isFinite(opts.timeoutS) || opts.timeoutS <= 0) {
      throw new Error("--timeout must be a positive finite number > 0.");
    }
  }
  const timeoutMs =
    opts.timeoutS !== null && opts.timeoutS !== undefined
      ? Math.max(1, Math.round(opts.timeoutS * 1000))
      : undefined;

  const t0 = process.hrtime.bigint();
  // On POSIX with timeout, run in a tracked child subshell and kill only that child on TERM (never kill 0)
  const effectiveCmd =
    timeoutMs !== undefined && process.platform !== "win32"
      ? `(${command}) & _benchy_pid=$!; trap 'kill -KILL $_benchy_pid 2>/dev/null; exit 143' TERM; wait $_benchy_pid`
      : command;

  const res = spawnSync(effectiveCmd, {
    shell: true,
    cwd: opts.cwd || undefined,
    input: opts.stdinBytes || undefined,
    timeout: timeoutMs,
    killSignal: process.platform === "win32" ? "SIGKILL" : "SIGTERM",
    maxBuffer: MAX_BUFFER_BYTES,
    stdio: [
      opts.stdinBytes ? "pipe" : "ignore",
      captureStdout ? "pipe" : "ignore",
      "pipe",
    ],
    encoding: "utf8",
  });
  const wallMs = Number(process.hrtime.bigint() - t0) / 1e6;

  if (res.error) {
    if (res.error.code === "ETIMEDOUT") {
      throw new BenchmarkCommandError(
        `${role} timed out after ${opts.timeoutS}s: ${command}`,
        1
      );
    }
    throw new BenchmarkCommandError(
      `${role} execution failed (${res.error.code || "ERROR"}): ${res.error.message}`,
      1
    );
  }
  const rc = res.status === null ? 1 : res.status;
  const stdoutText = captureStdout && res.stdout ? String(res.stdout) : "";
  const errSnip = res.stderr ? String(res.stderr).trim().slice(0, STDERR_SNIPPET_LIMIT) : "";
  return { rc, outText: rc === 0 ? stdoutText : errSnip || stdoutText, wallMs };
}

function compileMetricRegex(pattern) {
  if (!pattern) return null;
  try {
    return new RegExp(pattern);
  } catch (err) {
    throw new Error(`Invalid --metric-regex '${pattern}': ${err.message}`);
  }
}

export function executeSingleSample(command, index, opts, compiledRe = null, warnedState = null) {
  if (opts.prepare) {
    const prep = runShell(opts.prepare, { ...opts, stdinBytes: null }, false, "Prepare command");
    if (prep.rc !== 0) {
      throw new BenchmarkCommandError(
        `Prepare command failed (exit ${prep.rc}): ${prep.outText}`,
        1
      );
    }
  }
  const { rc, outText, wallMs } = runShell(command, opts, compiledRe !== null, "Command");
  if (rc !== 0 && !opts.ignoreFailure) {
    throw new BenchmarkCommandError(
      `Command exited with status ${rc}: ${outText || command}`,
      1
    );
  }
  let customMetric = null;
  if (compiledRe && rc === 0) {
    const m = compiledRe.exec(outText);
    if (m) {
      const raw = String(m[1] !== undefined ? m[1] : m[0]).trim();
      if (raw.length > 0) {
        const parsed = Number(raw);
        if (Number.isFinite(parsed)) customMetric = parsed;
      }
    }
  }
  let trackedSizeBytes = null;
  if (opts.trackSize) {
    const target = path.isAbsolute(opts.trackSize)
      ? opts.trackSize
      : path.resolve(opts.cwd || process.cwd(), opts.trackSize);
    try {
      const st = fs.statSync(target);
      if (st.isFile()) {
        trackedSizeBytes = st.size;
      } else if (warnedState && !warnedState.missingSize) {
        console.error(`benchy warning: --track-size path is not a regular file: ${target}`);
        warnedState.missingSize = true;
      }
    } catch {
      if (warnedState && !warnedState.missingSize) {
        console.error(`benchy warning: --track-size file not found: ${target}`);
        warnedState.missingSize = true;
      }
    }
  }
  return {
    index,
    wallMs,
    exitCode: rc,
    customMetric,
    trackedSizeBytes,
  };
}

function relativeCiHalfwidthPct(samples) {
  const n = samples.length;
  if (n < 5) return 100;
  const avg = mean(samples);
  if (avg <= 1e-12) return 0;
  const sd = Math.sqrt(sampleVariance(samples, avg));
  const tCrit = tCritical95(n - 1);
  return ((tCrit * (sd / Math.sqrt(n))) / avg) * 100;
}

export function buildBenchmarkResult(label, command, records, opts) {
  const wallSamples = records.map((r) => r.wallMs);
  const rawMean = mean(wallSamples);
  const stats = summarize(wallSamples);
  const metricVals = records
    .map((r) => r.customMetric)
    .filter((v) => v !== null);
  const sizeVals = records
    .map((r) => r.trackedSizeBytes)
    .filter((v) => v !== null);
  const failed = records.filter((r) => r.exitCode !== 0).length;

  if (opts.metricRegex && metricVals.length === 0 && records.length > 0) {
    console.error(
      `benchy warning: --metric-regex '${opts.metricRegex}' matched 0 of ${records.length} runs.`
    );
  }

  let opsPerSec = null;
  let nsPerOp = null;
  if (opts.ops && opts.ops > 0 && rawMean > 1e-12) {
    opsPerSec = roundHalfAway(opts.ops / (rawMean / 1000), 2);
    nsPerOp = roundHalfAway((rawMean * 1e6) / opts.ops, 2);
  }

  // Note: Node.js spawnSync does not expose per-child getrusage; CPU/RSS fields remain null.
  return {
    label,
    command,
    stats,
    samples_ms: wallSamples.map((x) => roundHalfAway(x, 4)),
    user_mean_ms: null,
    sys_mean_ms: null,
    peak_rss_kb: null,
    ops_per_sec: opsPerSec,
    ns_per_op: nsPerOp,
    custom_metric_stats: metricVals.length ? summarize(metricVals) : null,
    tracked_size_bytes: sizeVals.length ? sizeVals[sizeVals.length - 1] : null,
    failed_runs: failed,
    environment: getEnvironmentInfo(),
  };
}

export function runBenchmark(label, command, opts) {
  const warmup = opts.warmup ?? 2;
  const runs = opts.runs ?? 10;
  if (!Number.isInteger(runs) || runs < 1) throw new Error("--runs must be >= 1.");
  if (!Number.isInteger(warmup) || warmup < 0) throw new Error("--warmup must be >= 0.");
  const compiledRe = compileMetricRegex(opts.metricRegex);
  const maxRuns = opts.auto ? Math.max(runs, opts.maxRuns ?? 40) : runs;
  const targetCi = opts.targetCiPct ?? 3.0;
  const warnedState = { missingSize: false };

  for (let i = 0; i < warmup; i++) {
    executeSingleSample(command, -(warmup - i), opts, null);
  }
  const records = [];
  for (let i = 0; i < maxRuns; i++) {
    records.push(executeSingleSample(command, i, opts, compiledRe, warnedState));
    if (opts.auto && records.length >= Math.max(5, runs)) {
      if (relativeCiHalfwidthPct(records.map((r) => r.wallMs)) <= targetCi) {
        break;
      }
    }
  }
  return buildBenchmarkResult(label, command, records, opts);
}

export function runInterleaved(entries, cfg) {
  const warmup = cfg.warmup ?? 2;
  const runs = cfg.runs ?? 10;
  if (!Number.isInteger(runs) || runs < 1) throw new Error("--runs must be >= 1.");
  if (!Number.isInteger(warmup) || warmup < 0) throw new Error("--warmup must be >= 0.");
  const compiled = entries.map((e) => compileMetricRegex(e.opts.metricRegex));
  const warnedStates = entries.map(() => ({ missingSize: false }));
  const limit = cfg.auto ? Math.max(runs, cfg.maxRuns ?? 40) : runs;
  const targetCi = cfg.targetCiPct ?? 3.0;

  for (let w = 0; w < warmup; w++) {
    for (let idx = 0; idx < entries.length; idx++) {
      executeSingleSample(entries[idx].command, -(warmup - w), entries[idx].opts, null);
    }
  }
  const perEntry = entries.map(() => []);
  const order = [];
  for (let i = 0; i < limit; i++) {
    for (let idx = 0; idx < entries.length; idx++) {
      const rec = executeSingleSample(
        entries[idx].command,
        i,
        entries[idx].opts,
        compiled[idx],
        warnedStates[idx]
      );
      perEntry[idx].push(rec);
      order.push(entries[idx].label);
    }
    if (cfg.auto && i + 1 >= Math.max(5, runs)) {
      const allStable = perEntry.every(
        (recs) => relativeCiHalfwidthPct(recs.map((r) => r.wallMs)) <= targetCi
      );
      if (allStable) break;
    }
  }
  const results = entries.map((e, idx) =>
    buildBenchmarkResult(e.label, e.command, perEntry[idx], e.opts)
  );
  return { results, order };
}
