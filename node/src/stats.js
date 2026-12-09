// Pure-stdlib statistical engine for benchy (Node 18+ parity with Python & Rust).

export const SPEEDUP_CAP = 1_000_000.0;
export const ZERO_BASE_DELTA_CAP = 1_000_000.0;

export function roundHalfAway(val, digits) {
  if (!Number.isFinite(val)) return 0;
  const f = 10 ** digits;
  const rounded = Math.floor(Math.abs(val) * f + 0.5) / f;
  if (rounded === 0) return 0;
  return val < 0 ? -rounded : rounded;
}

function welford(values) {
  if (!values.length) return [0, 0];
  let avg = 0;
  let m2 = 0;
  for (let i = 0; i < values.length; i++) {
    const x = values[i];
    const delta = x - avg;
    avg += delta / (i + 1);
    const delta2 = x - avg;
    m2 += delta * delta2;
  }
  return [avg, m2];
}

export function mean(values) {
  if (!values.length) return 0;
  return welford(values)[0];
}

export function sampleVariance(values, avg = null) {
  const n = values.length;
  if (n < 2) return 0;
  if (avg === null) {
    const [, m2] = welford(values);
    return Math.max(0, m2 / (n - 1));
  }
  let acc = 0;
  let corr = 0;
  for (const x of values) {
    const d = x - avg;
    acc += d * d;
    corr += d;
  }
  return Math.max(0, (acc - (corr * corr) / n) / (n - 1));
}

export function percentile(sortedValues, p) {
  if (!sortedValues.length) return 0;
  if (sortedValues.length === 1) return sortedValues[0];
  const pFinite = Number.isFinite(p) ? p : 0;
  const pClamped = Math.max(0, Math.min(100, pFinite));
  const rank = (pClamped / 100) * (sortedValues.length - 1);
  const lo = Math.floor(rank);
  const hi = Math.ceil(rank);
  if (lo === hi) return sortedValues[lo];
  const frac = rank - lo;
  return sortedValues[lo] + frac * (sortedValues[hi] - sortedValues[lo]);
}

export function detectOutliers(values) {
  if (values.length < 4) return [];
  const sv = [...values].sort((a, b) => a - b);
  const q1 = percentile(sv, 25);
  const q3 = percentile(sv, 75);
  const iqr = q3 - q1;
  if (iqr > 1e-12) {
    const lo = q1 - 1.5 * iqr;
    const hi = q3 + 1.5 * iqr;
    const out = [];
    for (let i = 0; i < values.length; i++) {
      if (values[i] < lo || values[i] > hi) out.push(i);
    }
    return out;
  }
  const med = percentile(sv, 50);
  const devs = values.map((v) => Math.abs(v - med)).sort((a, b) => a - b);
  const mad = percentile(devs, 50);
  const out = [];
  if (mad <= 1e-12) {
    for (let i = 0; i < values.length; i++) {
      if (Math.abs(values[i] - med) > 1e-9) out.push(i);
    }
    return out;
  }
  for (let i = 0; i < values.length; i++) {
    if (Math.abs(values[i] - med) / (1.4826 * mad) > 3.5) out.push(i);
  }
  return out;
}

export function detectBimodality(values) {
  const n = values.length;
  if (n < 8) return false;
  const [m, m2] = welford(values);
  const popVar = m2 / n;
  if (popVar <= 1e-12) return false;
  const popSd = Math.sqrt(popVar);
  const sv = [...values].sort((a, b) => a - b);
  const p50 = percentile(sv, 50);
  const p99 = percentile(sv, 99);

  let m3 = 0;
  let m4 = 0;
  for (const x of values) {
    const z = (x - m) / popSd;
    const z2 = z * z;
    m3 += z2 * z;
    m4 += z2 * z2;
  }
  const g1Pop = m3 / n;
  const g2Pop = m4 / n - 3.0;
  const g1 = (Math.sqrt(n * (n - 1)) / (n - 2)) * g1Pop;
  const g2 = ((n - 1) / ((n - 2) * (n - 3))) * ((n + 1) * g2Pop + 6.0);
  const finiteTerm = (3.0 * (n - 1) * (n - 1)) / ((n - 2) * (n - 3));
  const bcDenom = g2 + finiteTerm;
  const bc = bcDenom > 1e-12 ? (g1 * g1 + 1.0) / bcDenom : 0;

  const totalRange = sv[n - 1] - sv[0];
  if (totalRange <= 1e-12) return false;
  // Interior gaps with >= 2 elements on each side: i in [1, n - 3]
  let maxGap = 0;
  for (let i = 1; i < n - 2; i++) {
    const g = sv[i + 1] - sv[i];
    if (g > maxGap) maxGap = g;
  }
  const gapRatio = maxGap / totalRange;
  return (bc > 0.555 && gapRatio > 0.3) || (p50 > 0 && p99 / p50 >= 3.0 && gapRatio > 0.3);
}

export function summarize(valuesMs) {
  if (!valuesMs.length) {
    return {
      count: 0,
      min_ms: 0,
      max_ms: 0,
      mean_ms: 0,
      stddev_ms: 0,
      p50_ms: 0,
      p95_ms: 0,
      p99_ms: 0,
      mad_ms: 0,
      cv_pct: 0,
      outlier_indices: [],
      bimodal: false,
      noisy: false,
    };
  }
  const sv = [...valuesMs].sort((a, b) => a - b);
  const [avg, m2] = welford(valuesMs);
  const varVal = valuesMs.length >= 2 ? Math.max(0, m2 / (valuesMs.length - 1)) : 0;
  const sd = Math.sqrt(varVal);
  const p50 = percentile(sv, 50);
  const p95 = percentile(sv, 95);
  const p99 = percentile(sv, 99);
  const mad = percentile(
    valuesMs.map((v) => Math.abs(v - p50)).sort((a, b) => a - b),
    50
  );
  const cvPct = avg > 1e-12 ? (sd / avg) * 100 : 0;
  return {
    count: valuesMs.length,
    min_ms: roundHalfAway(sv[0], 4),
    max_ms: roundHalfAway(sv[sv.length - 1], 4),
    mean_ms: roundHalfAway(avg, 4),
    stddev_ms: roundHalfAway(sd, 4),
    p50_ms: roundHalfAway(p50, 4),
    p95_ms: roundHalfAway(p95, 4),
    p99_ms: roundHalfAway(p99, 4),
    mad_ms: roundHalfAway(mad, 4),
    cv_pct: roundHalfAway(cvPct, 2),
    outlier_indices: detectOutliers(valuesMs),
    bimodal: detectBimodality(valuesMs),
    noisy: cvPct > 15.0,
  };
}

// High-accuracy double-precision erf (< 1e-15 error, matching Python math.erf)
export function erf(x) {
  if (!Number.isFinite(x)) return x > 0 ? 1 : x < 0 ? -1 : 0;
  const sign = x < 0 ? -1 : 1;
  const ax = Math.abs(x);
  if (ax === 0) return 0;
  if (ax > 6.0) return sign;
  if (ax < 3.5) {
    // Power series: erf(x) = (2/sqrt(pi)) * exp(-x^2) * sum_{k>=0} (2^k x^(2k+1)) / (1*3*...*(2k+1))
    const x2 = ax * ax;
    let term = ax;
    let sum = term;
    for (let k = 1; k <= 120; k++) {
      term *= (2 * x2) / (2 * k + 1);
      sum += term;
      if (Math.abs(term) <= Math.abs(sum) * 1e-16) break;
    }
    const val = (2 / Math.sqrt(Math.PI)) * Math.exp(-x2) * sum;
    return sign * Math.min(1, val);
  }
  // Lentz continued fraction for erfc(x) = (exp(-x^2)/sqrt(pi)) * (1/(x + (1/2)/(x + 1/(x + (3/2)/...))))
  const fpmin = 1e-30;
  let b = ax;
  let c = 1 / fpmin;
  let d = 1 / b;
  let h = d;
  for (let k = 1; k <= 120; k++) {
    const a = k * 0.5;
    d = ax + a * d;
    if (Math.abs(d) < fpmin) d = fpmin;
    c = ax + a / c;
    if (Math.abs(c) < fpmin) c = fpmin;
    d = 1 / d;
    const del = d * c;
    h *= del;
    if (Math.abs(del - 1) < 1e-15) break;
  }
  const erfcVal = (Math.exp(-ax * ax) / Math.sqrt(Math.PI)) * h;
  return sign * Math.max(0, Math.min(1, 1 - erfcVal));
}

function normalCdf(x) {
  return 0.5 * (1 + erf(x / Math.SQRT2));
}

export function lgamma(z) {
  if (!Number.isFinite(z)) return Number.POSITIVE_INFINITY;
  if (z <= 0) {
    if (Number.isInteger(z)) return Number.POSITIVE_INFINITY;
    const sinPiZ = Math.abs(Math.sin(Math.PI * z));
    if (sinPiZ === 0) return Number.POSITIVE_INFINITY;
    return Math.log(Math.PI / sinPiZ) - lgamma(1 - z);
  }
  const cof = [
    76.18009172947146, -86.50532032941677, 24.01409824083091,
    -1.231739572450155, 0.1208650973866179e-2, -0.5395239384953e-5,
  ];
  const x = z;
  let y = z;
  let tmp = x + 5.5;
  tmp -= (x + 0.5) * Math.log(tmp);
  let ser = 1.000000000190015;
  for (let j = 0; j < cof.length; j++) {
    y += 1;
    ser += cof[j] / y;
  }
  return -tmp + Math.log((2.5066282746310005 * ser) / x);
}

function betacf(a, b, x) {
  const maxIter = 400;
  const fpmin = 1e-30;
  const qab = a + b;
  const qap = a + 1;
  const qam = a - 1;
  let c = 1;
  let d = 1 - (qab * x) / qap;
  if (Math.abs(d) < fpmin) d = fpmin;
  d = 1 / d;
  let h = d;
  for (let m = 1; m <= maxIter; m++) {
    const m2 = 2 * m;
    let aa = (m * (b - m) * x) / ((qam + m2) * (a + m2));
    d = 1 + aa * d;
    if (Math.abs(d) < fpmin) d = fpmin;
    c = 1 + aa / c;
    if (Math.abs(c) < fpmin) c = fpmin;
    d = 1 / d;
    h *= d * c;
    aa = (-(a + m) * (qab + m) * x) / ((a + m2) * (qap + m2));
    d = 1 + aa * d;
    if (Math.abs(d) < fpmin) d = fpmin;
    c = 1 + aa / c;
    if (Math.abs(c) < fpmin) c = fpmin;
    d = 1 / d;
    const del = d * c;
    h *= del;
    if (Math.abs(del - 1) < 3e-12) return h;
  }
  return h;
}

function regularizedIncompleteBeta(a, b, x) {
  if (!Number.isFinite(x) || x <= 0) return 0;
  if (x >= 1) return 1;
  if (a <= 0 || b <= 0) return 1;
  const logBt =
    lgamma(a + b) - lgamma(a) - lgamma(b) + a * Math.log(x) + b * Math.log(1 - x);
  const bt = logBt > -745 ? Math.exp(logBt) : 0;
  const res =
    x < (a + 1) / (a + b + 2)
      ? (bt * betacf(a, b, x)) / a
      : 1 - (bt * betacf(b, a, 1 - x)) / b;
  if (!Number.isFinite(res)) return 1;
  return Math.max(0, Math.min(1, res));
}

export function welchTTest(a, b) {
  const n1 = a.length;
  const n2 = b.length;
  if (n1 < 2 || n2 < 2) return [0, 1];
  const [m1, m2A] = welford(a);
  const [m2, m2B] = welford(b);
  const v1 = Math.max(0, m2A / (n1 - 1));
  const v2 = Math.max(0, m2B / (n2 - 1));
  const se2 = v1 / n1 + v2 / n2;
  if (se2 <= 1e-18) {
    if (Math.abs(m2 - m1) <= 1e-12) return [0, 1];
    return [m2 > m1 ? 1e6 : -1e6, 0];
  }
  const tStat = (m2 - m1) / Math.sqrt(se2);
  const dfDen = (v1 / n1) ** 2 / (n1 - 1) + (v2 / n2) ** 2 / (n2 - 1);
  const df = dfDen > 1e-18 ? (se2 * se2) / dfDen : n1 + n2 - 2;
  const x = df / (df + tStat * tStat);
  const pVal = regularizedIncompleteBeta(df / 2, 0.5, x);
  return [tStat, Math.max(0, Math.min(1, pVal))];
}

function exactMwTwoTailedP(n1, n2, uMin) {
  const maxU = n1 * n2;
  if (uMin < 0) return 0;
  if (uMin > maxU) return 1;
  let prevB = Array.from({ length: n1 + 1 }, () => new Float64Array(maxU + 1));
  for (let aIdx = 0; aIdx <= n1; aIdx++) prevB[aIdx][0] = 1;
  for (let bIdx = 1; bIdx <= n2; bIdx++) {
    const currB = Array.from({ length: n1 + 1 }, () => new Float64Array(maxU + 1));
    currB[0][0] = 1;
    for (let aIdx = 1; aIdx <= n1; aIdx++) {
      const lim = aIdx * bIdx;
      for (let u = 0; u <= lim; u++) {
        let ways = prevB[aIdx][u];
        if (u >= bIdx) ways += currB[aIdx - 1][u - bIdx];
        currB[aIdx][u] = ways;
      }
    }
    prevB = currB;
  }
  const dist = prevB[n1];
  let total = 0;
  for (let u = 0; u <= maxU; u++) total += dist[u];
  if (total <= 0) return 1;
  let tail = 0;
  for (let u = 0; u <= uMin; u++) tail += dist[u];
  return Math.max(0, Math.min(1, 2 * (tail / total)));
}

export function mannWhitneyU(a, b) {
  const n1 = a.length;
  const n2 = b.length;
  if (n1 < 1 || n2 < 1) return [0, 1];
  const combined = [
    ...a.map((v) => [v, 0]),
    ...b.map((v) => [v, 1]),
  ].sort((x, y) => x[0] - y[0]);
  const n = n1 + n2;
  const ranks = new Array(n).fill(0);
  let tieTerm = 0;
  let i = 0;
  while (i < n) {
    let j = i;
    while (j + 1 < n && combined[j + 1][0] === combined[i][0]) j++;
    const avgRank = (i + j + 2) / 2;
    for (let k = i; k <= j; k++) ranks[k] = avgRank;
    const tCount = j - i + 1;
    if (tCount > 1) tieTerm += tCount ** 3 - tCount;
    i = j + 1;
  }
  let r1 = 0;
  for (let idx = 0; idx < n; idx++) {
    if (combined[idx][1] === 0) r1 += ranks[idx];
  }
  const u1 = r1 - (n1 * (n1 + 1)) / 2;
  const u2 = n1 * n2 - u1;
  const u = Math.min(u1, u2);
  if (tieTerm === 0 && n1 <= 12 && n2 <= 12) {
    return [u, exactMwTwoTailedP(n1, n2, Math.round(u))];
  }
  const mu = (n1 * n2) / 2;
  const denomN = n * (n - 1);
  const tieCorr = denomN > 0 ? tieTerm / denomN : 0;
  const sigma2 = ((n1 * n2) / 12) * (n + 1 - tieCorr);
  if (sigma2 <= 1e-18) return [u, 1];
  const z = Math.max(0, (Math.abs(u - mu) - 0.5) / Math.sqrt(sigma2));
  const pVal = 2 * (1 - normalCdf(z));
  return [u, Math.max(0, Math.min(1, pVal))];
}

export function compareSamples(baselineMs, candidateMs, opts = {}) {
  const thresholdPct = opts.thresholdPct ?? 5.0;
  const alpha = opts.alpha ?? 0.05;
  const expectFasterPct = opts.expectFasterPct ?? null;
  const baselineMemKb = opts.baselineMemKb ?? null;
  const candidateMemKb = opts.candidateMemKb ?? null;
  const maxMemIncreasePct = opts.maxMemIncreasePct ?? null;
  const baselineSizeBytes = opts.baselineSizeBytes ?? null;
  const candidateSizeBytes = opts.candidateSizeBytes ?? null;
  const maxSizeIncreasePct = opts.maxSizeIncreasePct ?? null;

  if (expectFasterPct !== null && (!Number.isFinite(expectFasterPct) || expectFasterPct <= 0)) {
    throw new Error("--expect-faster must be a positive number > 0.");
  }

  const [bMean, bM2] = welford(baselineMs);
  const [cMean, cM2] = welford(candidateMs);
  const bSorted = [...baselineMs].sort((a, b) => a - b);
  const cSorted = [...candidateMs].sort((a, b) => a - b);
  const bP50Raw = percentile(bSorted, 50);
  const cP50Raw = percentile(cSorted, 50);

  const deltaPctRaw = bMean > 1e-12 ? ((cMean - bMean) / bMean) * 100 : (cMean > 1e-12 ? ZERO_BASE_DELTA_CAP : 0);
  const p50DeltaPctRaw = bP50Raw > 1e-12 ? ((cP50Raw - bP50Raw) / bP50Raw) * 100 : 0;
  let speedup = 1.0;
  if (bMean <= 1e-12) {
    speedup = 1.0;
  } else if (cMean <= 1e-12) {
    speedup = SPEEDUP_CAP;
  } else {
    speedup = bMean / cMean;
  }
  const deltaPctCmp = roundHalfAway(deltaPctRaw, 2);

  const [tStat, welchP] = welchTTest(baselineMs, candidateMs);
  const [uStat, mwP] = mannWhitneyU(baselineMs, candidateMs);

  const n1 = baselineMs.length;
  const n2 = candidateMs.length;
  const v1 = n1 >= 2 ? Math.max(0, bM2 / (n1 - 1)) : 0;
  const v2 = n2 >= 2 ? Math.max(0, cM2 / (n2 - 1)) : 0;
  const denomDf = n1 + n2 - 2;
  const pooledSd =
    denomDf > 0 ? Math.sqrt(Math.max(0, ((n1 - 1) * v1 + (n2 - 1) * v2) / denomDf)) : 0;
  const effectD = pooledSd > 1e-12 ? (cMean - bMean) / pooledSd : 0;

  const minP = Math.min(welchP, mwP);
  const significant = minP < alpha / 2 || (welchP < alpha && mwP < alpha);
  const testName = welchP <= mwP ? "Welch" : "Mann-Whitney";

  let memDeltaPct = null;
  if (baselineMemKb !== null && candidateMemKb !== null) {
    if (baselineMemKb > 0) {
      memDeltaPct = roundHalfAway(((candidateMemKb - baselineMemKb) / baselineMemKb) * 100, 2);
    } else if (candidateMemKb > 0) {
      memDeltaPct = ZERO_BASE_DELTA_CAP;
    } else {
      memDeltaPct = 0;
    }
  }
  let sizeDeltaPct = null;
  if (baselineSizeBytes !== null && candidateSizeBytes !== null) {
    if (baselineSizeBytes > 0) {
      sizeDeltaPct = roundHalfAway(
        ((candidateSizeBytes - baselineSizeBytes) / baselineSizeBytes) * 100,
        2
      );
    } else if (candidateSizeBytes > 0) {
      sizeDeltaPct = ZERO_BASE_DELTA_CAP;
    } else {
      sizeDeltaPct = 0;
    }
  }

  const gateFailures = [];
  if (maxMemIncreasePct !== null && memDeltaPct !== null && memDeltaPct > maxMemIncreasePct) {
    gateFailures.push(
      `Peak RSS increased by ${memDeltaPct >= 0 ? "+" : ""}${memDeltaPct.toFixed(2)}% (limit: +${maxMemIncreasePct.toFixed(1)}%).`
    );
  }
  if (maxSizeIncreasePct !== null && sizeDeltaPct !== null && sizeDeltaPct > maxSizeIncreasePct) {
    gateFailures.push(
      `Tracked artifact size increased by ${sizeDeltaPct >= 0 ? "+" : ""}${sizeDeltaPct.toFixed(2)}% (limit: +${maxSizeIncreasePct.toFixed(1)}%).`
    );
  }

  let timingVerdict = "PASS";
  let timingReason = `Delta ${deltaPctCmp >= 0 ? "+" : ""}${deltaPctCmp.toFixed(2)}% is within +/-${thresholdPct.toFixed(1)}% threshold.`;
  if (expectFasterPct !== null) {
    if (deltaPctCmp <= -expectFasterPct && significant) {
      timingVerdict = "IMPROVEMENT";
      timingReason = `Verified speedup of ${(-deltaPctCmp).toFixed(2)}% (target >= ${expectFasterPct.toFixed(1)}%, ${testName} p=${minP.toFixed(4)}).`;
    } else {
      timingVerdict = "FAILED_EXPECTATION";
      timingReason = `Expected >= ${expectFasterPct.toFixed(1)}% statistically significant speedup, got ${deltaPctCmp >= 0 ? "+" : ""}${deltaPctCmp.toFixed(2)}% (${testName} p=${minP.toFixed(4)}).`;
    }
  } else if (deltaPctCmp > thresholdPct) {
    if (significant) {
      timingVerdict = "REGRESSION";
      timingReason = `Slowdown of +${deltaPctCmp.toFixed(2)}% exceeds +${thresholdPct.toFixed(1)}% threshold (${testName} p=${minP.toFixed(4)}).`;
    } else {
      timingVerdict = "INCONCLUSIVE";
      timingReason = `Observed +${deltaPctCmp.toFixed(2)}% slowdown, but not statistically significant (${testName} p=${minP.toFixed(4)}, alpha=${alpha}).`;
    }
  } else if (deltaPctCmp < -thresholdPct) {
    if (significant) {
      timingVerdict = "IMPROVEMENT";
      timingReason = `Speedup of ${(-deltaPctCmp).toFixed(2)}% exceeds ${thresholdPct.toFixed(1)}% threshold (${testName} p=${minP.toFixed(4)}).`;
    } else {
      timingVerdict = "INCONCLUSIVE";
      timingReason = `Observed ${(-deltaPctCmp).toFixed(2)}% speedup, but not statistically significant (${testName} p=${minP.toFixed(4)}, alpha=${alpha}).`;
    }
  }

  let verdict;
  let reason;
  if (gateFailures.length > 0) {
    verdict = "REGRESSION";
    if (timingVerdict === "REGRESSION" || timingVerdict === "FAILED_EXPECTATION") {
      gateFailures.push(timingReason);
    }
    reason = gateFailures.join(" ");
  } else {
    verdict = timingVerdict;
    reason = timingReason;
  }

  return {
    baseline_mean_ms: roundHalfAway(bMean, 4),
    candidate_mean_ms: roundHalfAway(cMean, 4),
    baseline_p50_ms: roundHalfAway(bP50Raw, 4),
    candidate_p50_ms: roundHalfAway(cP50Raw, 4),
    delta_pct: deltaPctCmp,
    p50_delta_pct: roundHalfAway(p50DeltaPctRaw, 2),
    speedup: roundHalfAway(speedup, 3),
    welch_t: roundHalfAway(tStat, 4),
    welch_p: roundHalfAway(welchP, 6),
    mann_whitney_u: roundHalfAway(uStat, 2),
    mann_whitney_p: roundHalfAway(mwP, 6),
    effect_size_d: roundHalfAway(effectD, 3),
    significant,
    verdict,
    reason,
    mem_delta_pct: memDeltaPct,
    size_delta_pct: sizeDeltaPct,
  };
}

export function estimateComplexity(points) {
  const valid = points.filter(
    ([n, t]) => Number.isFinite(n) && Number.isFinite(t) && n > 0 && t >= 0
  );
  const distinctNs = new Set(valid.map(([n]) => n));
  if (valid.length < 3 || distinctNs.size < 3) return ["insufficient-data", 0];
  const ns = valid.map(([n]) => n);
  const ys = valid.map(([, t]) => t);
  const yMean = mean(ys);
  let ssTot = 0;
  for (const y of ys) ssTot += (y - yMean) ** 2;
  if (ssTot <= 1e-12) return ["~O(1)", 1];
  const relSpread = (Math.max(...ys) - Math.min(...ys)) / Math.max(yMean, 1e-9);
  if (Math.max(...ns) / Math.min(...ns) >= 4 && relSpread < 0.15) {
    const flatScore = Math.max(0, Math.min(1, 1 - relSpread));
    return ["~O(1)", roundHalfAway(flatScore, 4)];
  }
  const models = [
    ["~O(log n)", ns.map((n) => Math.log2(n + 1))],
    ["~O(n)", ns],
    ["~O(n log n)", ns.map((n) => n * Math.log2(n + 1))],
    ["~O(n^2)", ns.map((n) => n * n)],
    ["~O(n^3)", ns.map((n) => n * n * n)],
  ];
  let bestLabel = "~O(1)";
  let bestR2 = 0;
  let found = false;
  for (const [label, xs] of models) {
    const xMean = mean(xs);
    let denom = 0;
    let num = 0;
    for (let i = 0; i < xs.length; i++) {
      denom += (xs[i] - xMean) ** 2;
      num += (xs[i] - xMean) * (ys[i] - yMean);
    }
    if (denom <= 1e-18) continue;
    const slope = num / denom;
    if (slope < 0) continue;
    const intercept = yMean - slope * xMean;
    let ssRes = 0;
    for (let i = 0; i < xs.length; i++) {
      const pred = slope * xs[i] + intercept;
      ssRes += (ys[i] - pred) ** 2;
    }
    const r2 = 1 - ssRes / ssTot;
    if (!found || r2 > bestR2) {
      found = true;
      bestR2 = r2;
      bestLabel = label;
    }
  }
  if (!found) return ["~O(1)", 0];
  return [bestLabel, roundHalfAway(Math.max(0, Math.min(1, bestR2)), 4)];
}
