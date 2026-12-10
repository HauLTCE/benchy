import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { main as cliMain } from "../src/cli.js";
import { compareGitRefs, bisectPerformance } from "../src/git.js";
import {
  exportCsv,
  formatCompareMarkdown,
  formatCompareTerminal,
  renderSvgBadge,
  sparkline,
} from "../src/reporter.js";
import {
  SPEEDUP_CAP,
  ZERO_BASE_DELTA_CAP,
  compareSamples,
  detectBimodality,
  estimateComplexity,
  mannWhitneyU,
  mean,
  percentile,
  roundHalfAway,
  sampleVariance,
} from "../src/stats.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const BIN_PATH = path.resolve(__dirname, "../bin/benchy.js");

function runBin(args, cwd) {
  return spawnSync(process.execPath, [BIN_PATH, ...args], {
    cwd,
    encoding: "utf8",
    timeout: 60000,
  });
}

test("stats: Welford, clamping, rounding, exact MW U, Holm, caps, gates, bimodal, Big-O", () => {
  const base = 1e9;
  const offsetVals = [base + 1, base + 2, base + 3, base + 4, base + 5];
  assert.ok(Math.abs(mean(offsetVals) - (base + 3)) < 1e-6);
  assert.ok(Math.abs(sampleVariance(offsetVals) - 2.5) < 1e-6);

  assert.equal(percentile([1, 2, 3, 4], -5), 1);
  assert.equal(percentile([1, 2, 3, 4], 120), 4);
  assert.equal(roundHalfAway(2.5, 0), 3);
  assert.equal(roundHalfAway(-2.5, 0), -3);

  const [u, pExact] = mannWhitneyU([1, 2, 3, 4, 5], [6, 7, 8, 9, 10]);
  assert.equal(u, 0);
  assert.ok(Math.abs(pExact - 2 / 252) < 1e-6);

  const identical = compareSamples([10, 10, 10, 10, 10], [10, 10, 10, 10, 10]);
  assert.equal(identical.verdict, "PASS");
  assert.equal(identical.welch_p, 1);

  const zeroBase = compareSamples([0, 0, 0], [5, 5.1, 4.9]);
  assert.equal(zeroBase.delta_pct, ZERO_BASE_DELTA_CAP);
  const zeroCand = compareSamples([5, 5.1, 4.9], [0, 0, 0]);
  assert.equal(zeroCand.speedup, SPEEDUP_CAP);

  const fast = [10.0, 10.2, 9.9, 10.1, 10.0, 9.8, 10.3, 10.1];
  const slow = [15.0, 15.2, 14.9, 15.1, 15.0, 14.8, 15.3, 15.1];
  const reg = compareSamples(fast, slow, {
    thresholdPct: 5,
    alpha: 0.05,
    baselineMemKb: 1000,
    candidateMemKb: 1500,
    maxMemIncreasePct: 10,
    baselineSizeBytes: 1000,
    candidateSizeBytes: 1300,
    maxSizeIncreasePct: 5,
  });
  assert.equal(reg.verdict, "REGRESSION");
  assert.ok(reg.reason.includes("Peak RSS"));
  assert.ok(reg.reason.includes("Tracked artifact size"));
  assert.ok(reg.reason.includes("Slowdown"));

  const imp = compareSamples(slow, fast, { thresholdPct: 5, alpha: 0.05 });
  assert.equal(imp.verdict, "IMPROVEMENT");

  const failExp = compareSamples([10, 10.1, 9.9, 10, 10.2, 9.8], [9.7, 9.8, 9.6, 9.7, 9.9, 9.6], {
    expectFasterPct: 15,
  });
  assert.equal(failExp.verdict, "FAILED_EXPECTATION");

  assert.equal(detectBimodality([5, 5.1, 4.9, 5, 5.2, 40, 41, 39.5, 40.5, 40.2]), true);
  assert.equal(detectBimodality([10, 10.1, 9.9, 10.2, 9.8, 10.05, 9.95, 10, 10.1, 9.9]), false);

  const [quadLabel, quadR2] = estimateComplexity([
    [10, 1],
    [20, 4],
    [40, 16],
    [80, 64],
  ]);
  assert.equal(quadLabel, "~O(n^2)");
  assert.ok(quadR2 > 0.99);

  const [cubicLabel, cubicR2] = estimateComplexity([
    [10, 1],
    [20, 8],
    [40, 64],
    [80, 512],
  ]);
  assert.equal(cubicLabel, "~O(n^3)");
  assert.ok(cubicR2 > 0.99);

  assert.equal(estimateComplexity([[10, 1], [10, 2], [20, 4]])[0], "insufficient-data");
  assert.deepEqual(estimateComplexity([[10, 50], [20, 30], [40, 10]]), ["~O(1)", 0]);
});

test("reporter: SVG XML escaping, CSV formula sanitization, Markdown escaping, sparkline", () => {
  const svg = renderSvgBadge("<script>&\"'super_long_label_exceeding_twenty_eight_chars", 2.5, "UNKNOWN");
  assert.ok(!svg.includes("<script>"));
  assert.ok(svg.includes("&lt;script&gt;"));
  assert.ok(svg.includes("#57606a"));

  const csv = exportCsv({ "=CMD()": [1.2345], "+1": [2.0] });
  assert.ok(csv.includes("'=CMD()"));
  assert.ok(csv.includes("'+1"));
  assert.ok(!csv.includes("\r\n"));

  const payload = {
    mode: "check",
    baseline: { label: "a|b`c", stats: { mean_ms: 10, p50_ms: 10, p95_ms: 11 } },
    candidate: { label: "d|e", stats: { mean_ms: 12, p50_ms: 12, p95_ms: 13 } },
    comparison: {
      delta_pct: 20,
      p50_delta_pct: 20,
      speedup: 0.833,
      welch_p: 0.001,
      mann_whitney_p: 0.002,
      effect_size_d: 2.5,
      verdict: "REGRESSION",
      reason: "Slowdown",
      mem_delta_pct: 5,
      size_delta_pct: 2,
    },
  };
  assert.ok(formatCompareTerminal(payload).startsWith("benchy check:"));
  const md = formatCompareMarkdown(payload);
  assert.ok(md.includes("a\\|b\\`c"));
  assert.ok(md.includes("Effect size (d)"));
  assert.equal(sparkline([1, 2, 3, 4]).length, 4);
});

test("git worktree isolation preserves dirty files, cleans up, and bisects regression", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "benchy-node-git-"));
  try {
    const git = (args) => execFileSync("git", args, { cwd: tmp, stdio: "pipe" }).toString("utf8").trim();
    git(["init"]);
    git(["checkout", "-B", "main"]);
    git(["config", "user.email", "test@benchy.dev"]);
    git(["config", "user.name", "benchy test"]);
    git(["config", "commit.gpgsign", "false"]);

    const shas = [];
    const delays = [2, 2, 150, 150];
    for (let i = 0; i < delays.length; i++) {
      fs.writeFileSync(
        path.join(tmp, "work.js"),
        `// commit ${i}\nconst end = Date.now() + ${delays[i]}; while (Date.now() < end) {}\n`,
        "utf8"
      );
      git(["add", "work.js"]);
      git(["commit", "--no-gpg-sign", "-m", `commit ${i}`]);
      shas.push(git(["rev-parse", "HEAD"]));
    }

    const dirtyPath = path.join(tmp, "dirty.txt");
    fs.writeFileSync(dirtyPath, "uncommitted-work", "utf8");

    const cmp = compareGitRefs(
      tmp,
      shas[0],
      shas[2],
      `"${process.execPath}" work.js`,
      { runs: 8, warmup: 1 },
      { thresholdPct: 40 }
    );
    assert.equal(cmp.comparison.verdict, "REGRESSION");
    assert.equal(fs.readFileSync(dirtyPath, "utf8"), "uncommitted-work");
    assert.equal(git(["worktree", "list"]).split(/\r?\n/).length, 1);

    const bi = bisectPerformance(
      tmp,
      shas[0],
      shas[3],
      `"${process.execPath}" work.js`,
      { runs: 8, warmup: 1 },
      { thresholdPct: 40 }
    );
    assert.equal(bi.first_bad_commit, shas[2]);
    assert.ok(Array.isArray(bi.steps) && bi.steps.length >= 1);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
  }
});

test("cli: doctor, run, check, diff, suite, param, demo, timeout, and validation", () => {
  assert.equal(cliMain(["--version"]), 0);
  assert.equal(cliMain(["--help"]), 0);
  assert.equal(cliMain(["run", "--help"]), 0);
  assert.equal(cliMain(["bogus-subcommand"]), 2);
  assert.equal(cliMain(["run", "--cmd", `"${process.execPath}" -e "1"`, "--runs", "0"]), 2);
  assert.equal(cliMain(["run", "--cmd", `"${process.execPath}" -e "1"`, "--timeout", "-1"]), 2);
  assert.equal(cliMain(["run", "--cmd", `"${process.execPath}" -e "1"`, "--unknown-flag"]), 2);
  assert.equal(cliMain(["run", "--cmd", `"${process.execPath}" -e "1"`, "--param", "n=1,2;id"]), 2);

  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "benchy-node-cli-"));
  try {
    const baseFile = path.join(tmp, "base.json");
    const runRes = runBin(
      [
        "run",
        "--cmd",
        `"${process.execPath}" -e "console.log('val=7.5')"`,
        "--runs",
        "3",
        "--warmup",
        "0",
        "--metric-regex",
        "val=([0-9.]+)",
        "--save-baseline",
        baseFile,
        "--json",
      ],
      tmp
    );
    assert.equal(runRes.status, 0, runRes.stderr);
    const runJson = JSON.parse(runRes.stdout);
    assert.equal(runJson.custom_metric_stats.mean_ms, 7.5);

    const chkRes = runBin(
      ["check", "--baseline", baseFile, "--cmd", `"${process.execPath}" -e "1"`, "--runs", "3", "--warmup", "0", "--threshold", "500", "--json"],
      tmp
    );
    assert.equal(chkRes.status, 0, chkRes.stderr);
    assert.equal(JSON.parse(chkRes.stdout).mode, "check");

    const envCmd =
      process.platform === "win32"
        ? `set FOO=1 && "${process.execPath}" -e "1"`
        : `FOO=1 "${process.execPath}" -e "1"`;
    const diffRes = runBin(
      [
        "diff",
        "--cmd",
        envCmd,
        "--cmd",
        `second="${process.execPath}" -e "1"`,
        "--runs",
        "2",
        "--warmup",
        "0",
        "--threshold",
        "500",
        "--json",
      ],
      tmp
    );
    assert.equal(diffRes.status, 0, diffRes.stderr);
    const diffJson = JSON.parse(diffRes.stdout);
    assert.deepEqual(
      diffJson.entries.map((e) => e.label),
      ["cmd1", "second"]
    );

    const demoRes = runBin(["demo", "--runs", "8", "--warmup", "1", "--json"], tmp);
    assert.equal(demoRes.status, 0, demoRes.stderr);
    assert.equal(JSON.parse(demoRes.stdout).comparison.verdict, "REGRESSION");

    const toRes = runBin(
      ["run", "--cmd", `"${process.execPath}" -e "setTimeout(()=>{}, 1500)"`, "--runs", "1", "--warmup", "0", "--timeout", "0.2"],
      os.tmpdir()
    );
    assert.equal(toRes.status, 1);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
  }
});
