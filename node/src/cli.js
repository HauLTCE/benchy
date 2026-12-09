import fs from "node:fs";
import path from "node:path";
import { runDoctor } from "./doctor.js";
import {
  GitOperationError,
  bisectPerformance,
  compareGitRefs,
  getCurrentSha,
  runDemo,
} from "./git.js";
import {
  appendHistory,
  exportCsv,
  formatCompareMarkdown,
  formatCompareTerminal,
  formatDiffMarkdown,
  formatDiffTerminal,
  formatDoctorTerminal,
  formatRunMarkdown,
  formatRunTerminal,
  renderSvgBadge,
} from "./reporter.js";
import { BenchmarkCommandError, runBenchmark, runInterleaved } from "./runner.js";
import { compareSamples, estimateComplexity } from "./stats.js";

const VERSION = "1.0.0";
const PARAM_FORBIDDEN_RE = /[;|&`$\n\r]/;
const DIFF_LABEL_RE = /^[A-Za-z][A-Za-z0-9_.-]*$/;
const ENV_VAR_RE = /^[A-Z][A-Z0-9_]*$/;
const VALID_FORMATS = new Set(["terminal", "markdown", "pr", "json"]);

const BOOL_FLAGS = new Set(["json", "ignore-failure", "auto", "strict", "help", "version"]);

const SUBCOMMAND_FLAGS = {
  run: new Set([
    "cmd", "label", "param", "save-baseline", "history",
    "runs", "warmup", "timeout", "prepare", "stdin", "ops", "metric-regex",
    "track-size", "ignore-failure", "auto", "max-runs", "target-ci",
    "json", "format", "export-csv", "badge", "help", "version",
  ]),
  compare: new Set([
    "cmd", "repo", "setup",
    "runs", "warmup", "timeout", "prepare", "stdin", "ops", "metric-regex",
    "track-size", "ignore-failure", "auto", "max-runs", "target-ci",
    "json", "format", "export-csv", "badge",
    "threshold", "alpha", "expect-faster", "max-mem-increase", "max-size-increase",
    "help", "version",
  ]),
  diff: new Set([
    "cmd",
    "runs", "warmup", "timeout", "prepare", "stdin", "ops", "metric-regex",
    "track-size", "ignore-failure", "auto", "max-runs", "target-ci",
    "json", "format", "export-csv", "badge",
    "threshold", "alpha", "expect-faster", "max-mem-increase", "max-size-increase",
    "help", "version",
  ]),
  check: new Set([
    "baseline", "cmd", "label",
    "runs", "warmup", "timeout", "prepare", "stdin", "ops", "metric-regex",
    "track-size", "ignore-failure", "auto", "max-runs", "target-ci",
    "json", "format", "export-csv", "badge",
    "threshold", "alpha", "expect-faster", "max-mem-increase", "max-size-increase",
    "help", "version",
  ]),
  bisect: new Set([
    "cmd", "repo", "setup",
    "runs", "warmup", "timeout", "prepare", "stdin", "ops", "metric-regex",
    "track-size", "ignore-failure", "auto", "max-runs", "target-ci",
    "json", "format",
    "threshold", "alpha", "max-mem-increase", "max-size-increase",
    "help", "version",
  ]),
  suite: new Set(["config", "json", "format", "export-csv", "help", "version"]),
  doctor: new Set(["json", "strict", "help", "version"]),
  demo: new Set(["runs", "warmup", "json", "help", "version"]),
};

function parseFlags(args, allowedFlags) {
  const flags = { cmdList: [] };
  const positional = [];
  let afterDoubleDash = false;

  for (let i = 0; i < args.length; i++) {
    const a = args[i];
    if (afterDoubleDash) {
      positional.push(a);
      continue;
    }
    if (a === "--") {
      afterDoubleDash = true;
      continue;
    }
    if (a === "-h" || a === "--help") {
      flags.help = true;
      continue;
    }
    if (a === "--version") {
      flags.version = true;
      continue;
    }
    if (a.startsWith("--")) {
      const body = a.slice(2);
      const eq = body.indexOf("=");
      let key;
      let val;
      if (eq !== -1) {
        key = body.slice(0, eq);
        val = body.slice(eq + 1);
      } else {
        key = body;
      }

      if (allowedFlags && !allowedFlags.has(key)) {
        throw new Error(`Unknown flag '--${key}'`);
      }

      if (BOOL_FLAGS.has(key)) {
        if (eq !== -1) throw new Error(`Flag '--${key}' does not take a value`);
        if (key === "json") flags.asJson = true;
        else if (key === "ignore-failure") flags.ignoreFailure = true;
        else if (key === "auto") flags.auto = true;
        else if (key === "strict") flags.strict = true;
        continue;
      }

      if (eq === -1) {
        if (i + 1 >= args.length || args[i + 1].startsWith("--")) {
          throw new Error(`Missing value for --${key}`);
        }
        val = args[++i];
      }

      if (key === "cmd") {
        flags.cmd = val;
        flags.cmdList.push(val);
      } else {
        flags[key] = val;
      }
    } else if (a.startsWith("-") && a.length > 1) {
      throw new Error(`Unknown flag '${a}'`);
    } else {
      positional.push(a);
    }
  }
  return { flags, positional };
}

function parseStrictInt(raw, name, minVal) {
  if (!/^-?\d+$/.test(String(raw).trim())) {
    throw new Error(`Invalid integer for --${name}: '${raw}'`);
  }
  const n = Number(raw);
  if (!Number.isSafeInteger(n) || n < minVal) {
    throw new Error(`--${name} must be an integer >= ${minVal}`);
  }
  return n;
}

function parseStrictFloat(raw, name, { minVal = null, exclusiveMin = false, maxVal = null, exclusiveMax = false } = {}) {
  const trimmed = String(raw).trim();
  if (!trimmed) throw new Error(`Invalid number for --${name}: '${raw}'`);
  const n = Number(trimmed);
  if (!Number.isFinite(n)) throw new Error(`Invalid number for --${name}: '${raw}'`);
  if (minVal !== null && (exclusiveMin ? n <= minVal : n < minVal)) {
    throw new Error(`--${name} must be ${exclusiveMin ? ">" : ">="} ${minVal}`);
  }
  if (maxVal !== null && (exclusiveMax ? n >= maxVal : n > maxVal)) {
    throw new Error(`--${name} must be ${exclusiveMax ? "<" : "<="} ${maxVal}`);
  }
  return n;
}

function validateFormat(flags) {
  if (flags.format !== undefined && !VALID_FORMATS.has(flags.format)) {
    throw new Error(`Invalid --format '${flags.format}' (choose terminal, markdown, pr, json)`);
  }
}

function buildRunOpts(flags) {
  validateFormat(flags);
  let stdinBytes = null;
  if (flags.stdin !== undefined) {
    let st;
    try {
      st = fs.statSync(flags.stdin);
    } catch {
      throw new Error(`Stdin file not found: ${flags.stdin}`);
    }
    if (!st.isFile()) throw new Error(`Stdin path is not a file: ${flags.stdin}`);
    stdinBytes = fs.readFileSync(flags.stdin);
  }
  return {
    runs: flags.runs !== undefined ? parseStrictInt(flags.runs, "runs", 1) : 10,
    warmup: flags.warmup !== undefined ? parseStrictInt(flags.warmup, "warmup", 0) : 2,
    timeoutS:
      flags.timeout !== undefined
        ? parseStrictFloat(flags.timeout, "timeout", { minVal: 0, exclusiveMin: true })
        : null,
    prepare: flags.prepare ?? null,
    stdinBytes,
    ignoreFailure: Boolean(flags.ignoreFailure),
    ops: flags.ops !== undefined ? parseStrictInt(flags.ops, "ops", 1) : null,
    metricRegex: flags["metric-regex"] ?? null,
    trackSize: flags["track-size"] ?? null,
    auto: Boolean(flags.auto),
    maxRuns: flags["max-runs"] !== undefined ? parseStrictInt(flags["max-runs"], "max-runs", 1) : 40,
    targetCiPct:
      flags["target-ci"] !== undefined
        ? parseStrictFloat(flags["target-ci"], "target-ci", { minVal: 0, exclusiveMin: true })
        : 3.0,
  };
}

function buildGateOpts(flags) {
  return {
    thresholdPct:
      flags.threshold !== undefined ? parseStrictFloat(flags.threshold, "threshold", { minVal: 0 }) : 5.0,
    alpha:
      flags.alpha !== undefined
        ? parseStrictFloat(flags.alpha, "alpha", { minVal: 0, exclusiveMin: true, maxVal: 1, exclusiveMax: true })
        : 0.05,
    expectFasterPct:
      flags["expect-faster"] !== undefined
        ? parseStrictFloat(flags["expect-faster"], "expect-faster", { minVal: 0, exclusiveMin: true })
        : null,
    maxMemIncreasePct:
      flags["max-mem-increase"] !== undefined
        ? parseStrictFloat(flags["max-mem-increase"], "max-mem-increase", { minVal: 0 })
        : null,
    maxSizeIncreasePct:
      flags["max-size-increase"] !== undefined
        ? parseStrictFloat(flags["max-size-increase"], "max-size-increase", { minVal: 0 })
        : null,
  };
}

function writeOutputFile(filePath, content, kind) {
  const resolved = path.resolve(filePath);
  if (fs.existsSync(resolved) && fs.statSync(resolved).isDirectory()) {
    throw new Error(`Cannot write ${kind} to directory: ${filePath}`);
  }
  try {
    fs.mkdirSync(path.dirname(resolved), { recursive: true });
    fs.writeFileSync(resolved, content, "utf8");
  } catch (err) {
    throw new Error(`Failed to write ${kind} to '${filePath}': ${err.message}`);
  }
}

function emitExports(flags, samplesMap, badgeInfo = null) {
  if (flags["export-csv"]) {
    writeOutputFile(flags["export-csv"], exportCsv(samplesMap), "CSV");
  }
  if (flags.badge && badgeInfo) {
    writeOutputFile(
      flags.badge,
      renderSvgBadge(badgeInfo.label, badgeInfo.deltaPct, badgeInfo.verdict),
      "SVG badge"
    );
  }
}

function parseDiffCmd(raw, idx) {
  const stripped = raw.trim();
  const eq = stripped.indexOf("=");
  if (eq > 0) {
    const prefix = stripped.slice(0, eq).trim();
    const rest = stripped.slice(eq + 1).trim();
    if (rest && DIFF_LABEL_RE.test(prefix) && !ENV_VAR_RE.test(prefix)) {
      return { label: prefix, command: rest };
    }
  }
  return { label: `cmd${idx + 1}`, command: raw };
}

function printSubcommandHelp(sub) {
  console.log(`Usage: benchy ${sub} [options]`);
  console.log(`Run 'benchy --help' for all subcommands.`);
}

export function main(argv) {
  if (!argv.length || argv[0] === "--help" || argv[0] === "-h") {
    console.log("benchy (Node.js) — Zero-dependency micro-benchmark & CI regression gate");
    console.log("Subcommands: run, compare, diff, check, bisect, suite, doctor, demo");
    return 0;
  }
  if (argv[0] === "--version") {
    console.log(`benchy ${VERSION}`);
    return 0;
  }

  const sub = argv[0];
  if (!Object.prototype.hasOwnProperty.call(SUBCOMMAND_FLAGS, sub)) {
    console.error(`benchy error: unknown subcommand '${sub}'`);
    return 2;
  }

  let parsed;
  try {
    parsed = parseFlags(argv.slice(1), SUBCOMMAND_FLAGS[sub]);
  } catch (err) {
    console.error(`benchy error: ${err.message}`);
    return 2;
  }
  const { flags, positional } = parsed;
  if (flags.help) {
    printSubcommandHelp(sub);
    return 0;
  }
  if (flags.version) {
    console.log(`benchy ${VERSION}`);
    return 0;
  }
  const useJson = Boolean(flags.asJson || flags.format === "json");

  try {
    if (sub === "doctor") {
      const payload = runDoctor();
      console.log(useJson ? JSON.stringify(payload, null, 2) : formatDoctorTerminal(payload));
      return flags.strict && payload.readiness === "UNSTABLE" ? 1 : 0;
    }
    if (sub === "demo") {
      const runs = flags.runs !== undefined ? parseStrictInt(flags.runs, "runs", 1) : 8;
      const warmup = flags.warmup !== undefined ? parseStrictInt(flags.warmup, "warmup", 0) : 1;
      const payload = runDemo(runs, warmup);
      console.log(useJson ? JSON.stringify(payload, null, 2) : formatCompareTerminal(payload));
      return 0;
    }
    if (sub === "run") {
      if (!flags.cmd) throw new Error("`benchy run` requires --cmd");
      const opts = buildRunOpts(flags);
      const label = flags.label || "run";
      if (flags.param !== undefined) {
        if (flags["save-baseline"] || flags.history || flags.badge) {
          throw new Error("--save-baseline, --history, and --badge are not supported with --param sweeps.");
        }
        const eq = flags.param.indexOf("=");
        if (eq < 1) throw new Error("--param must look like name=v1,v2,v3");
        const key = flags.param.slice(0, eq).trim();
        if (!key) throw new Error("--param key must not be empty.");
        const placeholder = `{${key}}`;
        if (!flags.cmd.includes(placeholder)) {
          throw new Error(`--param placeholder '${placeholder}' not found in --cmd.`);
        }
        const vals = flags.param
          .slice(eq + 1)
          .split(",")
          .map((v) => v.trim())
          .filter(Boolean);
        if (vals.length < 2) throw new Error("--param needs at least 2 comma-separated values.");
        for (const val of vals) {
          if (PARAM_FORBIDDEN_RE.test(val)) {
            throw new Error(`Unsafe shell metacharacter in --param value '${val}'.`);
          }
        }
        const entries = [];
        const points = [];
        const nonNumeric = [];
        const samplesMap = {};
        for (const val of vals) {
          const cmd = flags.cmd.replaceAll(placeholder, val);
          const res = runBenchmark(`${label}[${key}=${val}]`, cmd, opts);
          entries.push({ param_value: val, ...res });
          samplesMap[`${key}=${val}`] = res.samples_ms;
          const num = Number(val);
          if (Number.isFinite(num)) points.push([num, res.stats.mean_ms]);
          else nonNumeric.push(val);
        }
        if (nonNumeric.length) {
          console.error(
            `benchy warning: non-numeric --param values (${nonNumeric.join(", ")}) excluded from complexity fit.`
          );
        }
        const [complexity, r2] = estimateComplexity(points);
        const payload = { mode: "sweep", param: key, entries, complexity, r_squared: r2 };
        emitExports(flags, samplesMap);
        if (useJson) {
          console.log(JSON.stringify(payload, null, 2));
        } else {
          console.log(`benchy sweep (${key}): estimated ${complexity} (R^2=${r2.toFixed(4)})`);
          for (const e of entries) {
            console.log(
              `  ${key}=${e.param_value}: mean=${e.stats.mean_ms.toFixed(3)}ms  p50=${e.stats.p50_ms.toFixed(3)}ms  p95=${e.stats.p95_ms.toFixed(3)}ms`
            );
          }
        }
        return 0;
      }
      const res = runBenchmark(label, flags.cmd, opts);
      res.mode = "run";
      res.git_sha = getCurrentSha(".");
      if (flags["save-baseline"]) {
        writeOutputFile(flags["save-baseline"], JSON.stringify(res, null, 2), "baseline JSON");
      }
      let trend = null;
      if (flags.history) {
        trend = appendHistory(flags.history, {
          label,
          mean_ms: res.stats.mean_ms,
          p50_ms: res.stats.p50_ms,
        });
        res.history_trend_ms = trend;
      }
      const badgeVerdict = res.failed_runs > 0 ? "FAIL" : "PASS";
      emitExports(flags, { [label]: res.samples_ms }, { label, deltaPct: 0, verdict: badgeVerdict });
      if (useJson) console.log(JSON.stringify(res, null, 2));
      else if (flags.format === "markdown") console.log(formatRunMarkdown(res, false));
      else if (flags.format === "pr") console.log(formatRunMarkdown(res, true));
      else console.log(formatRunTerminal(res, trend));
      return 0;
    }
    if (sub === "compare") {
      if (positional.length < 2 || !flags.cmd) {
        throw new Error("`benchy compare` requires <refA> <refB> and --cmd");
      }
      const opts = buildRunOpts(flags);
      const gate = buildGateOpts(flags);
      const payload = compareGitRefs(flags.repo || ".", positional[0], positional[1], flags.cmd, opts, {
        setupCmd: flags.setup || null,
        ...gate,
      });
      const cmp = payload.comparison;
      const csvA = positional[0] === positional[1] ? `${positional[0]} (baseline)` : positional[0];
      const csvB = positional[0] === positional[1] ? `${positional[1]} (candidate)` : positional[1];
      emitExports(
        flags,
        { [csvA]: payload.baseline.samples_ms, [csvB]: payload.candidate.samples_ms },
        { label: `${positional[0]}..${positional[1]}`, deltaPct: cmp.delta_pct, verdict: cmp.verdict }
      );
      if (useJson) console.log(JSON.stringify(payload, null, 2));
      else if (flags.format === "markdown") console.log(formatCompareMarkdown(payload, false));
      else if (flags.format === "pr") console.log(formatCompareMarkdown(payload, true));
      else console.log(formatCompareTerminal(payload));
      return cmp.verdict === "REGRESSION" || cmp.verdict === "FAILED_EXPECTATION" ? 1 : 0;
    }
    if (sub === "diff") {
      if (flags.cmdList.length < 2) throw new Error("`benchy diff` requires at least two --cmd flags");
      const opts = buildRunOpts(flags);
      const gate = buildGateOpts(flags);
      const entries = flags.cmdList.map((raw, idx) => ({ ...parseDiffCmd(raw, idx), opts }));
      const { results, order } = runInterleaved(entries, opts);

      const pairwise = [];
      for (let idx = 1; idx < results.length; idx++) {
        const c = compareSamples(results[0].samples_ms, results[idx].samples_ms, {
          ...gate,
          baselineMemKb: results[0].peak_rss_kb,
          candidateMemKb: results[idx].peak_rss_kb,
          baselineSizeBytes: results[0].tracked_size_bytes,
          candidateSizeBytes: results[idx].tracked_size_bytes,
        });
        pairwise.push({ baseline: results[0].label, candidate: results[idx].label, ...c });
      }
      const comparison = compareSamples(results[0].samples_ms, results[1].samples_ms, {
        ...gate,
        baselineMemKb: results[0].peak_rss_kb,
        candidateMemKb: results[1].peak_rss_kb,
        baselineSizeBytes: results[0].tracked_size_bytes,
        candidateSizeBytes: results[1].tracked_size_bytes,
      });
      const payload = {
        mode: "diff",
        entries: results,
        comparison,
        comparisons: pairwise,
        interleaved_samples: order.length,
      };
      const csvMap = {};
      results.forEach((r, idx) => {
        const lbl = Object.prototype.hasOwnProperty.call(csvMap, r.label) ? `${r.label} (${idx + 1})` : r.label;
        csvMap[lbl] = r.samples_ms;
      });
      const failedCmp = pairwise.find(
        (p) => p.verdict === "REGRESSION" || p.verdict === "FAILED_EXPECTATION"
      );
      const badgeCmp = failedCmp || comparison;
      emitExports(flags, csvMap, {
        label: `${results[0].label} vs ${results[1].label}`,
        deltaPct: badgeCmp.delta_pct,
        verdict: badgeCmp.verdict,
      });
      if (useJson) console.log(JSON.stringify(payload, null, 2));
      else if (flags.format === "markdown") console.log(formatDiffMarkdown(payload, false));
      else if (flags.format === "pr") console.log(formatDiffMarkdown(payload, true));
      else console.log(formatDiffTerminal(payload));
      return failedCmp ? 1 : 0;
    }
    if (sub === "check") {
      if (!flags.baseline || !flags.cmd) throw new Error("`benchy check` requires --baseline and --cmd");
      if (!fs.existsSync(flags.baseline) || !fs.statSync(flags.baseline).isFile()) {
        throw new Error(`Baseline file not found: ${flags.baseline}`);
      }
      const baseline = JSON.parse(fs.readFileSync(flags.baseline, "utf8"));
      if (!baseline || typeof baseline !== "object" || !Array.isArray(baseline.samples_ms) || baseline.samples_ms.length < 1) {
        throw new Error("Invalid baseline JSON: 'samples_ms' must be a non-empty array");
      }
      for (const x of baseline.samples_ms) {
        if (typeof x !== "number" || !Number.isFinite(x)) {
          throw new Error(`Invalid baseline JSON: non-finite sample '${x}'`);
        }
      }
      const opts = buildRunOpts(flags);
      const gate = buildGateOpts(flags);
      const candLabel = flags.label || "candidate";
      const cand = runBenchmark(candLabel, flags.cmd, opts);
      const cmp = compareSamples(baseline.samples_ms, cand.samples_ms, {
        ...gate,
        baselineMemKb: baseline.peak_rss_kb ?? null,
        candidateMemKb: cand.peak_rss_kb ?? null,
        baselineSizeBytes: baseline.tracked_size_bytes ?? null,
        candidateSizeBytes: cand.tracked_size_bytes ?? null,
      });
      const payload = { mode: "check", baseline, candidate: cand, comparison: cmp };
      const baseLbl = String(baseline.label || "baseline");
      const csvCandLbl = candLabel === baseLbl ? `${candLabel} (candidate)` : candLabel;
      emitExports(
        flags,
        { [baseLbl]: baseline.samples_ms, [csvCandLbl]: cand.samples_ms },
        { label: candLabel, deltaPct: cmp.delta_pct, verdict: cmp.verdict }
      );
      if (useJson) console.log(JSON.stringify(payload, null, 2));
      else if (flags.format === "markdown") console.log(formatCompareMarkdown(payload, false));
      else if (flags.format === "pr") console.log(formatCompareMarkdown(payload, true));
      else console.log(formatCompareTerminal(payload));
      return cmp.verdict === "REGRESSION" || cmp.verdict === "FAILED_EXPECTATION" ? 1 : 0;
    }
    if (sub === "bisect") {
      if (positional.length < 2 || !flags.cmd) throw new Error("`benchy bisect` requires <good> <bad> and --cmd");
      const opts = buildRunOpts(flags);
      const gate = buildGateOpts(flags);
      const payload = bisectPerformance(flags.repo || ".", positional[0], positional[1], flags.cmd, opts, {
        setupCmd: flags.setup || null,
        ...gate,
      });
      if (useJson) {
        console.log(JSON.stringify(payload, null, 2));
      } else {
        console.log(
          `benchy bisect: first regressed commit is ${payload.first_bad_short} (${payload.first_bad_subject})`
        );
        const sign = payload.comparison.delta_pct >= 0 ? "+" : "";
        console.log(
          `  Delta: ${sign}${payload.comparison.delta_pct.toFixed(2)}%  (Welch p=${payload.comparison.welch_p.toFixed(6)}, steps=${payload.steps.length})`
        );
      }
      return 0;
    }
    if (sub === "suite") {
      validateFormat(flags);
      const cfgPath = flags.config || positional[0] || "benchy.json";
      if (!fs.existsSync(cfgPath) || !fs.statSync(cfgPath).isFile()) {
        throw new Error(`Suite config not found: ${cfgPath}`);
      }
      const cfg = JSON.parse(fs.readFileSync(cfgPath, "utf8"));
      if (!cfg || typeof cfg !== "object" || !Array.isArray(cfg.benchmarks)) {
        throw new Error(`Invalid suite config ${cfgPath}: 'benchmarks' must be an array`);
      }
      const suiteResults = [];
      const samplesMap = {};
      let anyFail = false;
      for (let idx = 0; idx < cfg.benchmarks.length; idx++) {
        const item = cfg.benchmarks[idx];
        if (!item || typeof item !== "object") {
          throw new Error(`Suite benchmark entry #${idx} must be an object.`);
        }
        if (typeof item.name !== "string" || !item.name.trim()) {
          throw new Error(`Suite benchmark entry #${idx} missing non-empty string 'name'.`);
        }
        if (typeof item.cmd !== "string" || !item.cmd.trim()) {
          throw new Error(`Suite benchmark entry '${item.name}' missing non-empty string 'cmd'.`);
        }
        let stdinBytes = null;
        if (item.stdin !== undefined && item.stdin !== null) {
          if (!fs.existsSync(item.stdin) || !fs.statSync(item.stdin).isFile()) {
            throw new Error(`Suite stdin file not found for '${item.name}': ${item.stdin}`);
          }
          stdinBytes = fs.readFileSync(item.stdin);
        }
        const res = runBenchmark(item.name, item.cmd, {
          runs: item.runs ?? 8,
          warmup: item.warmup ?? 2,
          timeoutS: item.timeout ?? null,
          prepare: item.prepare ?? null,
          stdinBytes,
          ignoreFailure: Boolean(item.ignore_failure),
          ops: item.ops ?? null,
          metricRegex: item.metric_regex ?? null,
          trackSize: item.track_size ?? null,
          auto: Boolean(item.auto),
          maxRuns: item.max_runs ?? 40,
          targetCiPct: item.target_ci ?? 3.0,
        });
        samplesMap[item.name] = res.samples_ms;
        let verdict = "PASS";
        if (
          item.max_mean_ms !== undefined &&
          item.max_mean_ms !== null &&
          res.stats.mean_ms > Number(item.max_mean_ms)
        ) {
          verdict = "REGRESSION";
          anyFail = true;
        }
        suiteResults.push({ name: item.name, verdict, max_mean_ms: item.max_mean_ms ?? null, result: res });
      }
      const payload = { mode: "suite", passed: !anyFail, benchmarks: suiteResults };
      emitExports(flags, samplesMap);
      if (useJson) {
        console.log(JSON.stringify(payload, null, 2));
      } else {
        console.log(
          suiteResults
            .map(
              (r) =>
                `  [${r.verdict}] ${r.name}: mean=${r.result.stats.mean_ms.toFixed(3)}ms  p95=${r.result.stats.p95_ms.toFixed(3)}ms`
            )
            .join("\n")
        );
      }
      return anyFail ? 1 : 0;
    }
    return 2;
  } catch (err) {
    if (err instanceof BenchmarkCommandError) {
      console.error(`benchy benchmark failure: ${err.message}`);
      return err.exitCode;
    }
    if (err instanceof GitOperationError || err instanceof Error) {
      console.error(`benchy error: ${err.message}`);
      return 2;
    }
    return 2;
  }
}
