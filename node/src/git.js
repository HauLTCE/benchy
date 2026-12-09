import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { BenchmarkCommandError, runInterleaved, runShell } from "./runner.js";
import { compareSamples } from "./stats.js";

export class GitOperationError extends Error {}

function git(args, cwd) {
  const res = spawnSync("git", args, { cwd, encoding: "utf8" });
  if (res.error) {
    throw new GitOperationError(`Failed to execute git (${res.error.code || "ERROR"}): ${res.error.message}`);
  }
  if (res.status !== 0) {
    throw new GitOperationError(
      (res.stderr || res.stdout || `git ${args.join(" ")} failed`).trim()
    );
  }
  return (res.stdout || "").trim();
}

export function resolveRepoRoot(cwd) {
  return git(["rev-parse", "--show-toplevel"], cwd);
}

export function resolveRef(repoRoot, ref) {
  return git(["rev-parse", "--verify", `${ref}^{commit}`], repoRoot);
}

function hasGitAncestor(cwd) {
  let cur = path.resolve(cwd);
  while (true) {
    if (fs.existsSync(path.join(cur, ".git"))) return true;
    const parent = path.dirname(cur);
    if (parent === cur) return false;
    cur = parent;
  }
}

export function getCurrentSha(cwd) {
  if (!hasGitAncestor(cwd)) return null;
  try {
    return git(["rev-parse", "--short", "HEAD"], cwd);
  } catch {
    return null;
  }
}

function isAncestor(repoRoot, ancestorSha, descendantSha) {
  const res = spawnSync("git", ["merge-base", "--is-ancestor", ancestorSha, descendantSha], {
    cwd: repoRoot,
    stdio: "ignore",
  });
  if (res.error) {
    throw new GitOperationError(`Failed to execute git: ${res.error.message}`);
  }
  return res.status === 0;
}

function listCommitsBetween(repoRoot, goodSha, badSha) {
  if (!isAncestor(repoRoot, goodSha, badSha)) {
    throw new GitOperationError(
      `Ref '${goodSha.slice(0, 10)}' is not an ancestor of '${badSha.slice(0, 10)}'.`
    );
  }
  let out = git(["rev-list", "--first-parent", "--reverse", `${goodSha}..${badSha}`], repoRoot);
  if (!out) {
    out = git(["rev-list", "--reverse", "--ancestry-path", `${goodSha}..${badSha}`], repoRoot);
  }
  const middle = out.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
  return [goodSha, ...middle];
}

function withWorktrees(repoRoot, refs, fn) {
  const shas = refs.map((r) => resolveRef(repoRoot, r));
  const baseTmp = fs.mkdtempSync(path.join(os.tmpdir(), "benchy-wt-"));
  const created = [];
  let cleaned = false;

  const cleanup = () => {
    if (cleaned) return;
    cleaned = true;
    for (let i = created.length - 1; i >= 0; i--) {
      spawnSync("git", ["worktree", "remove", "--force", created[i]], {
        cwd: repoRoot,
        stdio: "ignore",
      });
    }
    fs.rmSync(baseTmp, { recursive: true, force: true });
  };

  const onSigint = () => {
    cleanup();
    process.exit(130);
  };
  const onSigterm = () => {
    cleanup();
    process.exit(143);
  };
  process.once("SIGINT", onSigint);
  process.once("SIGTERM", onSigterm);

  try {
    const items = [];
    let warnedSubmodules = false;
    for (let i = 0; i < refs.length; i++) {
      const wtDir = path.join(baseTmp, `wt_${i}_${shas[i].slice(0, 8)}`);
      git(["worktree", "add", "--detach", wtDir, shas[i]], repoRoot);
      created.push(wtDir);
      if (!warnedSubmodules && fs.existsSync(path.join(wtDir, ".gitmodules"))) {
        console.error(
          "benchy note: .gitmodules detected; submodules are not initialized automatically in temporary worktrees."
        );
        warnedSubmodules = true;
      }
      items.push({ ref: refs[i], sha: shas[i], wtPath: wtDir });
    }
    return fn(items);
  } finally {
    cleanup();
    process.removeListener("SIGINT", onSigint);
    process.removeListener("SIGTERM", onSigterm);
  }
}

function runSetup(setupCmd, cwd, timeoutS) {
  const res = runShell(setupCmd, { cwd, timeoutS, stdinBytes: null }, false, "Setup command");
  if (res.rc !== 0) {
    throw new BenchmarkCommandError(
      `Setup command failed in ${path.basename(cwd)} (exit ${res.rc}): ${res.outText}`,
      1
    );
  }
}

function resolveWorktreeRunDir(wtPath, relSub, ref) {
  const runDir = relSub && relSub !== "." && !relSub.startsWith("..") ? path.join(wtPath, relSub) : wtPath;
  if (!fs.existsSync(runDir) || !fs.statSync(runDir).isDirectory()) {
    throw new GitOperationError(`Subdirectory '${relSub}' does not exist in ref '${ref}'.`);
  }
  return runDir;
}

function comparePairDirs(labelA, dirA, labelB, dirB, command, opts, gate) {
  const entries = [
    { label: labelA, command, opts: { ...opts, cwd: dirA } },
    { label: labelB, command, opts: { ...opts, cwd: dirB } },
  ];
  const { results, order } = runInterleaved(entries, {
    runs: opts.runs,
    warmup: opts.warmup,
    auto: opts.auto,
    maxRuns: opts.maxRuns,
    targetCiPct: opts.targetCiPct,
  });
  const comparison = compareSamples(results[0].samples_ms, results[1].samples_ms, {
    thresholdPct: gate.thresholdPct ?? 5.0,
    alpha: gate.alpha ?? 0.05,
    expectFasterPct: gate.expectFasterPct ?? null,
    baselineMemKb: results[0].peak_rss_kb,
    candidateMemKb: results[1].peak_rss_kb,
    maxMemIncreasePct: gate.maxMemIncreasePct ?? null,
    baselineSizeBytes: results[0].tracked_size_bytes,
    candidateSizeBytes: results[1].tracked_size_bytes,
    maxSizeIncreasePct: gate.maxSizeIncreasePct ?? null,
  });
  return { base: results[0], cand: results[1], comparison, total: order.length };
}

export function compareGitRefs(repoDir, refA, refB, command, opts, gate = {}) {
  const repoRoot = resolveRepoRoot(repoDir);
  const relSub = path.relative(path.resolve(repoRoot), path.resolve(repoDir));

  return withWorktrees(repoRoot, [refA, refB], (worktrees) => {
    const wtA = worktrees[0];
    const wtB = worktrees[1];
    const dirA = resolveWorktreeRunDir(wtA.wtPath, relSub, refA);
    const dirB = resolveWorktreeRunDir(wtB.wtPath, relSub, refB);
    if (gate.setupCmd) {
      runSetup(gate.setupCmd, dirA, opts.timeoutS);
      runSetup(gate.setupCmd, dirB, opts.timeoutS);
    }
    const { base, cand, comparison, total } = comparePairDirs(
      refA,
      dirA,
      refB,
      dirB,
      command,
      opts,
      gate
    );
    return {
      mode: "compare",
      command,
      refs: { baseline: refA, candidate: refB },
      shas: { baseline: wtA.sha, candidate: wtB.sha },
      baseline: base,
      candidate: cand,
      comparison,
      interleaved_samples: total,
    };
  });
}

export function bisectPerformance(repoDir, goodRef, badRef, command, opts, gate = {}) {
  const repoRoot = resolveRepoRoot(repoDir);
  const relSub = path.relative(path.resolve(repoRoot), path.resolve(repoDir));
  const goodSha = resolveRef(repoRoot, goodRef);
  const badSha = resolveRef(repoRoot, badRef);
  const commits = listCommitsBetween(repoRoot, goodSha, badSha);
  if (commits.length < 2) {
    throw new GitOperationError(`Need at least 2 commits between ${goodRef} and ${badRef}.`);
  }

  const steps = [];
  let lo = 0;
  let hi = commits.length - 1;

  withWorktrees(repoRoot, [goodSha], (goodWts) => {
    const goodDir = resolveWorktreeRunDir(goodWts[0].wtPath, relSub, goodRef);
    if (gate.setupCmd) runSetup(gate.setupCmd, goodDir, opts.timeoutS);

    const checkCommit = (candSha, runOpts) =>
      withWorktrees(repoRoot, [candSha], (candWts) => {
        const candDir = resolveWorktreeRunDir(candWts[0].wtPath, relSub, candSha.slice(0, 10));
        if (gate.setupCmd) runSetup(gate.setupCmd, candDir, runOpts.timeoutS);
        const { comparison } = comparePairDirs(
          goodSha.slice(0, 10),
          goodDir,
          candSha.slice(0, 10),
          candDir,
          command,
          runOpts,
          gate
        );
        return comparison;
      });

    const initialCmp = checkCommit(badSha, opts);
    if (initialCmp.verdict !== "REGRESSION") {
      throw new GitOperationError(
        `No regression verified between ${goodRef} and ${badRef} (verdict=${initialCmp.verdict}, delta=${initialCmp.delta_pct >= 0 ? "+" : ""}${initialCmp.delta_pct.toFixed(2)}%).`
      );
    }

    while (hi - lo > 1) {
      const mid = Math.floor((lo + hi) / 2);
      let cmp = checkCommit(commits[mid], opts);
      if (cmp.verdict === "INCONCLUSIVE") {
        const retryOpts = { ...opts, runs: Math.max((opts.runs ?? 10) * 2, (opts.runs ?? 10) + 4) };
        cmp = checkCommit(commits[mid], retryOpts);
      }
      steps.push({
        commit: commits[mid].slice(0, 10),
        delta_pct: cmp.delta_pct,
        welch_p: cmp.welch_p,
        verdict: cmp.verdict,
      });
      if (cmp.verdict === "INCONCLUSIVE") {
        throw new GitOperationError(
          `Bisect aborted: commit ${commits[mid].slice(0, 10)} remained INCONCLUSIVE after retry. Increase --runs or adjust --threshold.`
        );
      }
      if (cmp.verdict === "REGRESSION") hi = mid;
      else lo = mid;
    }
  });

  const culprit = commits[hi];
  const subject = git(["log", "-1", "--pretty=%s", culprit], repoRoot);
  const finalCmp = compareGitRefs(repoDir, commits[hi - 1], culprit, command, opts, gate);
  return {
    mode: "bisect",
    good_ref: goodRef,
    bad_ref: badRef,
    commits_scanned: commits.length,
    steps,
    first_bad_commit: culprit,
    first_bad_short: culprit.slice(0, 10),
    first_bad_subject: subject,
    comparison: finalCmp.comparison,
  };
}

export function runDemo(runs = 8, warmup = 1) {
  if (!Number.isInteger(runs) || runs < 1) throw new Error("--runs must be >= 1.");
  if (!Number.isInteger(warmup) || warmup < 0) throw new Error("--warmup must be >= 0.");
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "benchy-demo-"));
  try {
    git(["init"], tmp);
    git(["checkout", "-B", "main"], tmp);
    git(["config", "user.email", "demo@benchy.dev"], tmp);
    git(["config", "user.name", "benchy demo"], tmp);
    git(["config", "commit.gpgsign", "false"], tmp);
    const script = path.join(tmp, "work.js");
    fs.writeFileSync(script, "setTimeout(() => {}, 5);\n");
    git(["add", "work.js"], tmp);
    git(["commit", "--no-gpg-sign", "-m", "fast baseline"], tmp);
    git(["checkout", "-b", "regressed"], tmp);
    fs.writeFileSync(script, "setTimeout(() => {}, 40);\n");
    git(["add", "work.js"], tmp);
    git(["commit", "--no-gpg-sign", "-m", "accidental slowdown"], tmp);
    const cmd = `"${process.execPath}" work.js`;
    const res = compareGitRefs(
      tmp,
      "main",
      "regressed",
      cmd,
      { runs, warmup },
      { thresholdPct: 10, alpha: 0.05 }
    );
    res.mode = "demo";
    return res;
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
}
