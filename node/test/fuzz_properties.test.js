import assert from "node:assert/strict";
import test from "node:test";

import { main as cliMain } from "../src/cli.js";
import {
  exportCsv,
  formatCompareMarkdown,
  formatRunMarkdown,
  renderSvgBadge,
  sparkline,
} from "../src/reporter.js";
import {
  SPEEDUP_CAP,
  ZERO_BASE_DELTA_CAP,
  compareSamples,
  detectBimodality,
  detectOutliers,
  estimateComplexity,
  mannWhitneyU,
  mean,
  percentile,
  roundHalfAway,
  sampleVariance,
  summarize,
  welchTTest,
} from "../src/stats.js";

// 1. roundHalfAway (50 tests)
const roundValues = [
  0, -0, 0.5, -0.5, 1.5, -1.5, 2.5, -2.5, 0.125, -0.125,
  1e-9, -1e-9, 1234.56789, -1234.56789, Number.NaN, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY,
];
let rIdx = 0;
for (const v of roundValues) {
  for (const d of [0, 1, 2, 4]) {
    if (rIdx >= 50) break;
    const idx = rIdx++;
    test(`fuzz: roundHalfAway #${idx}`, () => {
      const r = roundHalfAway(v, d);
      assert.ok(Number.isFinite(r));
      if (!Number.isFinite(v) || v === 0) {
        assert.equal(r, 0);
      } else if (v > 0) {
        assert.ok(r >= 0);
      } else {
        assert.ok(r <= 0);
      }
    });
  }
}

// 2. percentile clamping & bounds (50 tests)
const pArrays = [
  [1],
  [1, 2],
  [1, 2, 3, 4, 5],
  [-10, -5, 0, 5, 10],
  [3, 3, 3, 3],
  [0.001, 0.002, 0.004, 0.008, 0.016, 0.032],
];
const pTargets = [-50, 0, 10, 25, 50, 75, 95, 99, 100, 200];
let pIdx = 0;
for (const arr of pArrays) {
  for (const p of pTargets) {
    if (pIdx >= 50) break;
    const idx = pIdx++;
    test(`fuzz: percentile bounds #${idx}`, () => {
      const sv = [...arr].sort((a, b) => a - b);
      const res = percentile(sv, p);
      assert.ok(Number.isFinite(res));
      assert.ok(res >= sv[0] - 1e-12 && res <= sv[sv.length - 1] + 1e-12);
    });
  }
}

// 3. Welford mean & sampleVariance (40 tests)
let wIdx = 0;
for (const off of [0, 1e6, 1e9, -1e6]) {
  for (const sc of [1, 0.01, 100]) {
    for (const n of [1, 2, 5, 12]) {
      if (wIdx >= 40) break;
      const idx = wIdx++;
      test(`fuzz: Welford precision #${idx}`, () => {
        const vals = Array.from({ length: n }, (_, i) => off + sc * i);
        const expectedMean = off + sc * (n - 1) / 2;
        assert.ok(Math.abs(mean(vals) - expectedMean) <= Math.max(1e-6, Math.abs(expectedMean) * 1e-9));
        const v = sampleVariance(vals);
        assert.ok(v >= 0);
        if (n >= 2) {
          const expectedVar = (sc ** 2) * n * (n + 1) / 12;
          assert.ok(Math.abs(v - expectedVar) <= Math.max(1e-6, Math.abs(expectedVar) * 1e-6));
        }
      });
    }
  }
}

// 4. Welch & Mann-Whitney symmetry (60 tests)
const samplePairs = [
  [[1, 2, 3], [4, 5, 6]],
  [[1, 1, 1, 1], [1, 1, 1, 1]],
  [[1, 1, 1, 1], [2, 2, 2, 2]],
  [[10, 10.2, 9.8, 10.1, 9.9], [10, 10.1, 9.9, 10.2, 9.8]],
  [[1, 2, 2, 3, 3, 4], [2, 3, 3, 4, 5, 6]],
  [[5, 5.1, 5.2, 5.3, 5.4, 5.5, 5.6], [15, 15.1, 15.2, 15.3, 15.4, 15.5, 15.6]],
  [[100, 101, 99, 100.5, 99.5], [100.1, 100.9, 99.1, 100.4, 99.6]],
  [[1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13], [14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26]],
  [[1], [2, 3]],
  [[0, 0, 0], [0, 0, 0]],
];
for (let i = 0; i < 60; i++) {
  const [a0, b0] = samplePairs[i % samplePairs.length];
  const scale = 1 + Math.floor(i / samplePairs.length) * 0.5;
  const a = a0.map((x) => x * scale);
  const b = b0.map((x) => x * scale);
  test(`fuzz: welch & mannWhitney symmetry #${i}`, () => {
    const [t1, p1] = welchTTest(a, b);
    const [t2, p2] = welchTTest(b, a);
    assert.ok(Number.isFinite(t1) && Number.isFinite(p1));
    assert.ok(Math.abs(t1 + t2) < 1e-9);
    assert.ok(Math.abs(p1 - p2) < 1e-9);
    assert.ok(p1 >= 0 && p1 <= 1);

    const [u1, mp1] = mannWhitneyU(a, b);
    const [u2, mp2] = mannWhitneyU(b, a);
    assert.ok(Math.abs(u1 - u2) < 1e-9);
    assert.ok(Math.abs(mp1 - mp2) < 1e-9);
    assert.ok(mp1 >= 0 && mp1 <= 1);
  });
}

// 5. Gate matrix (72 tests)
let gIdx = 0;
for (const thresholdPct of [1, 5, 50]) {
  for (const alpha of [0.01, 0.05]) {
    for (const expectFasterPct of [null, 10]) {
      for (const maxMemIncreasePct of [null, 10, 50]) {
        for (const maxSizeIncreasePct of [null, 10]) {
          if (gIdx >= 72) break;
          const idx = gIdx++;
          test(`fuzz: compareSamples gate matrix #${idx}`, () => {
            const res = compareSamples(
              [10, 10.1, 9.9, 10, 10.2, 9.8],
              [13, 13.1, 12.9, 13, 13.2, 12.8],
              {
                thresholdPct,
                alpha,
                expectFasterPct,
                baselineMemKb: 100,
                candidateMemKb: 120,
                maxMemIncreasePct,
                baselineSizeBytes: 100,
                candidateSizeBytes: 120,
                maxSizeIncreasePct,
              }
            );
            assert.ok(["PASS", "REGRESSION", "IMPROVEMENT", "INCONCLUSIVE", "FAILED_EXPECTATION"].includes(res.verdict));
            assert.ok(Number.isFinite(res.delta_pct) && Number.isFinite(res.speedup));
            assert.ok(res.speedup <= SPEEDUP_CAP);
            assert.ok(Math.abs(res.delta_pct) <= ZERO_BASE_DELTA_CAP);
          });
        }
      }
    }
  }
}

// 6. summarize, outliers, bimodality (40 tests)
for (let i = 0; i < 40; i++) {
  const vals = Array.from({ length: (i % 12) + 1 }, (_, k) => ((k * 7 + i) % 19) + 1);
  if (i % 5 === 0) vals.push(500);
  test(`fuzz: summarize & outliers #${i}`, () => {
    const st = summarize(vals);
    assert.equal(st.count, vals.length);
    assert.ok(st.min_ms <= st.p50_ms && st.p50_ms <= st.max_ms);
    assert.ok(st.p95_ms <= st.p99_ms + 1e-4);
    for (const oi of detectOutliers(vals)) {
      assert.ok(oi >= 0 && oi < vals.length);
    }
    assert.equal(typeof detectBimodality(vals), "boolean");
  });
}

// 7. estimateComplexity (36 tests)
const curves = [
  [(n) => 5, "~O(1)"],
  [(n) => Math.log2(n + 1), "~O(log n)"],
  [(n) => 2 * n, "~O(n)"],
  [(n) => n * Math.log2(n + 1), "~O(n log n)"],
  [(n) => 0.5 * n * n, "~O(n^2)"],
  [(n) => 0.01 * n * n * n, "~O(n^3)"],
];
for (let i = 0; i < 36; i++) {
  const [fn, expected] = curves[i % curves.length];
  const mult = 1 + Math.floor(i / curves.length) * 0.25;
  test(`fuzz: estimateComplexity #${i}`, () => {
    const pts = [10, 20, 40, 80, 160].map((n) => [n, fn(n) * mult]);
    const [label, r2] = estimateComplexity(pts);
    assert.equal(label, expected);
    assert.ok(r2 >= 0.95);
  });
}

// 8. reporter adversarial (50 tests)
const advLabels = [
  "simple",
  "<script>alert(1)</script>",
  "=CMD()|'/C calc'!A0",
  "+1+1",
  "-2+3",
  "@SUM(1,2)",
  "a|b`c\\d&e\"f'g",
  "unicode_🚀_label_exceeding_twenty_eight_characters_long",
  "\tindented",
  "normal_v1.2-rc1",
];
const verdicts = ["PASS", "IMPROVEMENT", "INCONCLUSIVE", "REGRESSION", "FAILED_EXPECTATION", "OTHER"];
for (let i = 0; i < 50; i++) {
  const lbl = advLabels[i % advLabels.length];
  const vrd = verdicts[i % verdicts.length];
  const dlt = [0, 12.34, -45.6, Number.NaN, Number.POSITIVE_INFINITY][i % 5];
  test(`fuzz: reporter adversarial #${i}`, () => {
    const svg = renderSvgBadge(lbl, dlt, vrd);
    assert.ok(svg.startsWith("<svg") && svg.endsWith("</svg>"));
    assert.ok(!svg.includes("<script>"));

    const csv = exportCsv({ [lbl]: [1, 2, Number.NaN] });
    assert.ok(csv.startsWith("label,run_index,wall_ms\n"));
    assert.ok(!csv.includes("\r\n"));

    const sp = sparkline([1, 2, 3, Number.isFinite(dlt) ? dlt : 0]);
    assert.equal(sp.length, 4);

    const mdRun = formatRunMarkdown({
      label: lbl,
      stats: { mean_ms: 1, p50_ms: 1, p95_ms: 1, p99_ms: 1, stddev_ms: 0, cv_pct: 0 },
    });
    assert.ok(mdRun.includes("benchy run:"));

    const mdCmp = formatCompareMarkdown({
      mode: "compare",
      baseline: { label: lbl, stats: { mean_ms: 1, p50_ms: 1, p95_ms: 1 } },
      candidate: { label: "cand", stats: { mean_ms: 2, p50_ms: 2, p95_ms: 2 } },
      comparison: {
        delta_pct: 100,
        p50_delta_pct: 100,
        speedup: 0.5,
        welch_p: 0.01,
        mann_whitney_p: 0.01,
        effect_size_d: 2,
        verdict: vrd,
        reason: "test",
      },
    });
    assert.ok(mdCmp.includes("benchy verdict:"));
  });
}

// 9. CLI validation (36 tests)
const invalidClis = [
  ["unknown-sub"],
  ["run"],
  ["compare"],
  ["compare", "main"],
  ["diff"],
  ["diff", "--cmd", "echo 1"],
  ["bisect"],
  ["bisect", "HEAD~1"],
  ["check"],
  ["check", "--baseline", "a.json"],
  ["run", "--cmd", "echo 1", "--runs", "0"],
  ["run", "--cmd", "echo 1", "--runs", "-5"],
  ["run", "--cmd", "echo 1", "--warmup", "-1"],
  ["run", "--cmd", "echo 1", "--timeout", "0"],
  ["run", "--cmd", "echo 1", "--timeout", "-1"],
  ["run", "--cmd", "echo 1", "--timeout", "nan"],
  ["run", "--cmd", "echo 1", "--ops", "0"],
  ["run", "--cmd", "echo 1", "--max-runs", "0"],
  ["run", "--cmd", "echo 1", "--target-ci", "0"],
  ["run", "--cmd", "echo 1", "--format", "xml"],
  ["compare", "a", "b", "--cmd", "echo 1", "--threshold", "-1"],
  ["compare", "a", "b", "--cmd", "echo 1", "--alpha", "0"],
  ["compare", "a", "b", "--cmd", "echo 1", "--alpha", "1"],
  ["compare", "a", "b", "--cmd", "echo 1", "--expect-faster", "0"],
  ["compare", "a", "b", "--cmd", "echo 1", "--max-mem-increase", "-1"],
  ["compare", "a", "b", "--cmd", "echo 1", "--max-size-increase", "-1"],
  ["run", "--cmd", "echo 1", "--param", "n=1"],
  ["run", "--cmd", "echo 1", "--param", "n=1,2"],
  ["run", "--cmd", "echo {n}", "--param", "n=1,2;rm"],
  ["run", "--cmd", "echo {n}", "--param", "n=1,2|cat"],
  ["run", "--cmd", "echo {n}", "--param", "n=1,2&id"],
  ["run", "--cmd", "echo {n}", "--param", "n=1,2$HOME"],
  ["run", "--cmd", "echo {n}", "--param", "n=1,2", "--badge", "b.svg"],
  ["run", "--cmd", "echo {n}", "--param", "n=1,2", "--history", "h.jsonl"],
  ["run", "--cmd", "echo {n}", "--param", "n=1,2", "--save-baseline", "b.json"],
  ["run", "--cmd", "echo 1", "--unknown-flag-xyz"],
];
for (let i = 0; i < invalidClis.length; i++) {
  const argv = invalidClis[i];
  test(`fuzz: CLI invalid exit 2 #${i}`, () => {
    assert.equal(cliMain(argv), 2);
  });
}
