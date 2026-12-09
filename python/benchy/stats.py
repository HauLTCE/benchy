"""Pure-stdlib statistical engine for benchy.

Implements percentiles, Welford mean/variance, dispersion (stddev, MAD, CV),
Welch's t-test, exact + asymptotic Mann-Whitney U test, Holm-Bonferroni gating,
outlier/bimodality diagnosis, and Big-O scaling fit.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

SPEEDUP_CAP = 1_000_000.0
ZERO_BASE_DELTA_CAP = 1_000_000.0


def round_half_away(val: float, digits: int) -> float:
    """Round half away from zero consistently across Python, Node.js, and Rust."""
    if not math.isfinite(val):
        return 0.0
    factor = 10.0**digits
    scaled = abs(val) * factor
    rounded = math.floor(scaled + 0.5) / factor
    if rounded == 0.0:
        return 0.0
    return -rounded if val < 0.0 else rounded


@dataclass
class SummaryStats:
    count: int
    min_ms: float
    max_ms: float
    mean_ms: float
    stddev_ms: float
    p50_ms: float
    p95_ms: float
    p99_ms: float
    mad_ms: float
    cv_pct: float
    outlier_indices: list[int]
    bimodal: bool
    noisy: bool

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass
class ComparisonResult:
    baseline_mean_ms: float
    candidate_mean_ms: float
    baseline_p50_ms: float
    candidate_p50_ms: float
    delta_pct: float
    p50_delta_pct: float
    speedup: float
    welch_t: float
    welch_p: float
    mann_whitney_u: float
    mann_whitney_p: float
    effect_size_d: float
    significant: bool
    verdict: str
    reason: str
    mem_delta_pct: float | None = None
    size_delta_pct: float | None = None

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def percentile(sorted_values: list[float], p: float) -> float:
    """Linearly interpolated percentile with p clamped to [0, 100]."""
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    if not math.isfinite(p):
        p = 0.0
    p_clamped = max(0.0, min(100.0, float(p)))
    rank = (p_clamped / 100.0) * (len(sorted_values) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return float(sorted_values[lo])
    frac = rank - lo
    return float(sorted_values[lo] + frac * (sorted_values[hi] - sorted_values[lo]))


def _welford(values: list[float]) -> tuple[float, float]:
    """Return (mean, m2) using Welford's numerically stable online algorithm."""
    if not values:
        return 0.0, 0.0
    avg = 0.0
    m2 = 0.0
    for idx, x in enumerate(values, start=1):
        delta = x - avg
        avg += delta / idx
        delta2 = x - avg
        m2 += delta * delta2
    return avg, m2


def mean(values: list[float]) -> float:
    if not values:
        return 0.0
    avg, _ = _welford(values)
    return avg


def sample_variance(values: list[float], avg: float | None = None) -> float:
    n = len(values)
    if n < 2:
        return 0.0
    if avg is None:
        _, m2 = _welford(values)
        return max(0.0, m2 / (n - 1))
    # Two-pass compensated sum when caller supplies avg
    acc = 0.0
    corr = 0.0
    for x in values:
        d = x - avg
        acc += d * d
        corr += d
    return max(0.0, (acc - (corr * corr) / n) / (n - 1))


def detect_outliers(values: list[float]) -> list[int]:
    """Identify outlier indices using Tukey IQR fences with MAD fallback."""
    if len(values) < 4:
        return []
    sv = sorted(values)
    q1 = percentile(sv, 25.0)
    q3 = percentile(sv, 75.0)
    iqr = q3 - q1
    if iqr > 1e-12:
        lo = q1 - 1.5 * iqr
        hi = q3 + 1.5 * iqr
        return [i for i, v in enumerate(values) if v < lo or v > hi]
    med = percentile(sv, 50.0)
    abs_devs = sorted(abs(v - med) for v in values)
    mad = percentile(abs_devs, 50.0)
    if mad <= 1e-12:
        return [i for i, v in enumerate(values) if abs(v - med) > 1e-9]
    return [i for i, v in enumerate(values) if abs(v - med) / (1.4826 * mad) > 3.5]


def detect_bimodality(values: list[float]) -> bool:
    """Detect bimodal distributions via finite-sample Sarle's BC + interior gap check."""
    n = len(values)
    if n < 8:
        return False
    m, m2 = _welford(values)
    pop_var = m2 / n
    if pop_var <= 1e-12:
        return False
    pop_sd = math.sqrt(pop_var)
    sv = sorted(values)
    p50 = percentile(sv, 50.0)
    p99 = percentile(sv, 99.0)

    # Consistent population moments with bias-corrected Sarle's finite-sample BC (Pfister et al.)
    g1_pop = sum(((x - m) / pop_sd) ** 3 for x in values) / n
    g2_pop = (sum(((x - m) / pop_sd) ** 4 for x in values) / n) - 3.0
    g1 = math.sqrt(n * (n - 1)) / (n - 2) * g1_pop
    g2 = ((n - 1) / ((n - 2) * (n - 3))) * ((n + 1) * g2_pop + 6.0)
    finite_term = 3.0 * ((n - 1) ** 2) / ((n - 2) * (n - 3))
    bc_denom = g2 + finite_term
    bc = (g1 * g1 + 1.0) / bc_denom if bc_denom > 1e-12 else 0.0

    # Check interior gaps where both clusters have >= 2 elements:
    # i in 1..(n - 2) exclusive => left is 0..=i (>= 2 elems), right is i+1..=n-1 (>= 2 elems).
    total_range = sv[-1] - sv[0]
    if total_range <= 1e-12:
        return False
    max_gap = max(sv[i + 1] - sv[i] for i in range(1, n - 2))
    gap_ratio = max_gap / total_range
    return (bc > 0.555 and gap_ratio > 0.30) or (p50 > 0 and (p99 / p50) >= 3.0 and gap_ratio > 0.30)


def summarize(values_ms: list[float]) -> SummaryStats:
    """Compute complete summary statistics for millisecond samples."""
    if not values_ms:
        return SummaryStats(
            count=0,
            min_ms=0.0,
            max_ms=0.0,
            mean_ms=0.0,
            stddev_ms=0.0,
            p50_ms=0.0,
            p95_ms=0.0,
            p99_ms=0.0,
            mad_ms=0.0,
            cv_pct=0.0,
            outlier_indices=[],
            bimodal=False,
            noisy=False,
        )
    sv = sorted(values_ms)
    avg, m2 = _welford(values_ms)
    var = max(0.0, m2 / (len(values_ms) - 1)) if len(values_ms) >= 2 else 0.0
    sd = math.sqrt(var)
    p50 = percentile(sv, 50.0)
    p95 = percentile(sv, 95.0)
    p99 = percentile(sv, 99.0)
    mad = percentile(sorted(abs(v - p50) for v in values_ms), 50.0)
    cv_pct = (sd / avg * 100.0) if avg > 1e-12 else 0.0
    outliers = detect_outliers(values_ms)
    bimodal = detect_bimodality(values_ms)
    return SummaryStats(
        count=len(values_ms),
        min_ms=round_half_away(sv[0], 4),
        max_ms=round_half_away(sv[-1], 4),
        mean_ms=round_half_away(avg, 4),
        stddev_ms=round_half_away(sd, 4),
        p50_ms=round_half_away(p50, 4),
        p95_ms=round_half_away(p95, 4),
        p99_ms=round_half_away(p99, 4),
        mad_ms=round_half_away(mad, 4),
        cv_pct=round_half_away(cv_pct, 2),
        outlier_indices=outliers,
        bimodal=bimodal,
        noisy=cv_pct > 15.0,
    )


def _normal_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for regularized incomplete beta function (Lentz)."""
    max_iter = 400
    eps = 3.0e-12
    fpmin = 1.0e-30
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            return h
    return h


def _regularized_incomplete_beta(a: float, b: float, x: float) -> float:
    if not math.isfinite(x) or x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    if a <= 0.0 or b <= 0.0:
        return 1.0
    log_bt = (
        math.lgamma(a + b)
        - math.lgamma(a)
        - math.lgamma(b)
        + a * math.log(x)
        + b * math.log(1.0 - x)
    )
    bt = math.exp(log_bt) if log_bt > -745.0 else 0.0
    if x < (a + 1.0) / (a + b + 2.0):
        res = bt * _betacf(a, b, x) / a
    else:
        res = 1.0 - bt * _betacf(b, a, 1.0 - x) / b
    if not math.isfinite(res):
        return 1.0
    return max(0.0, min(1.0, res))


def welch_t_test(a: list[float], b: list[float]) -> tuple[float, float]:
    """Two-tailed Welch's t-test returning (t_statistic, p_value).

    When both samples have zero variance (se^2 <= 1e-18) and distinct means,
    returns a finite sentinel t = +/-1e6 and p = 0.0 for deterministic JSON output.
    """
    n1, n2 = len(a), len(b)
    if n1 < 2 or n2 < 2:
        return 0.0, 1.0
    m1, m2_a = _welford(a)
    m2, m2_b = _welford(b)
    v1 = max(0.0, m2_a / (n1 - 1))
    v2 = max(0.0, m2_b / (n2 - 1))
    se2 = v1 / n1 + v2 / n2
    if se2 <= 1e-18:
        if abs(m2 - m1) <= 1e-12:
            return 0.0, 1.0
        return math.copysign(1e6, m2 - m1), 0.0
    t_stat = (m2 - m1) / math.sqrt(se2)
    df_num = se2 * se2
    df_den = ((v1 / n1) ** 2) / (n1 - 1) + ((v2 / n2) ** 2) / (n2 - 1)
    df = df_num / df_den if df_den > 1e-18 else float(n1 + n2 - 2)
    x = df / (df + t_stat * t_stat)
    p_val = _regularized_incomplete_beta(df / 2.0, 0.5, x)
    return t_stat, max(0.0, min(1.0, p_val))


def _exact_mw_two_tailed_p(n1: int, n2: int, u_min: int) -> float:
    """Exact two-tailed Mann-Whitney U p-value via DP for tie-free small samples."""
    max_u = n1 * n2
    if u_min < 0:
        return 0.0
    if u_min > max_u:
        return 1.0
    # Recurrence: f(a, b, u) = ways to interleave a zeros and b ones with u inversions
    # f(0, b, 0) = 1; f(a, 0, 0) = 1; f(a, b, u) = f(a-1, b, u-b) + f(a, b-1, u)
    prev_b = [[0] * (max_u + 1) for _ in range(n1 + 1)]
    for a_idx in range(n1 + 1):
        prev_b[a_idx][0] = 1
    for b_idx in range(1, n2 + 1):
        curr_b = [[0] * (max_u + 1) for _ in range(n1 + 1)]
        curr_b[0][0] = 1
        for a_idx in range(1, n1 + 1):
            lim = a_idx * b_idx
            for u in range(lim + 1):
                ways = prev_b[a_idx][u]
                if u >= b_idx:
                    ways += curr_b[a_idx - 1][u - b_idx]
                curr_b[a_idx][u] = ways
        prev_b = curr_b
    dist = prev_b[n1]
    total = sum(dist)
    if total <= 0:
        return 1.0
    tail = sum(dist[: u_min + 1])
    return max(0.0, min(1.0, 2.0 * (tail / total)))


def mann_whitney_u(a: list[float], b: list[float]) -> tuple[float, float]:
    """Two-tailed Mann-Whitney U test (exact DP for tie-free n1,n2 <= 12; normal approx otherwise)."""
    n1, n2 = len(a), len(b)
    if n1 < 1 or n2 < 1:
        return 0.0, 1.0
    combined: list[tuple[float, int]] = [(v, 0) for v in a] + [(v, 1) for v in b]
    combined.sort(key=lambda item: item[0])
    n = n1 + n2
    ranks = [0.0] * n
    tie_term = 0.0
    i = 0
    while i < n:
        j = i
        while j + 1 < n and combined[j + 1][0] == combined[i][0]:
            j += 1
        avg_rank = (i + j + 2) / 2.0
        for k in range(i, j + 1):
            ranks[k] = avg_rank
        t_count = j - i + 1
        if t_count > 1:
            tie_term += t_count**3 - t_count
        i = j + 1

    r1 = sum(ranks[idx] for idx in range(n) if combined[idx][1] == 0)
    u1 = r1 - n1 * (n1 + 1) / 2.0
    u2 = n1 * n2 - u1
    u = min(u1, u2)

    if tie_term == 0.0 and n1 <= 12 and n2 <= 12:
        p_exact = _exact_mw_two_tailed_p(n1, n2, int(round(u)))
        return u, p_exact

    mu = n1 * n2 / 2.0
    denom_n = n * (n - 1)
    tie_corr = (tie_term / denom_n) if denom_n > 0 else 0.0
    sigma2 = (n1 * n2 / 12.0) * ((n + 1) - tie_corr)
    if sigma2 <= 1e-18:
        return u, 1.0
    # Continuity correction
    z = (abs(u - mu) - 0.5) / math.sqrt(sigma2)
    if z < 0.0:
        z = 0.0
    p_val = 2.0 * (1.0 - _normal_cdf(z))
    return u, max(0.0, min(1.0, p_val))


def compare_samples(
    baseline_ms: list[float],
    candidate_ms: list[float],
    *,
    threshold_pct: float = 5.0,
    alpha: float = 0.05,
    expect_faster_pct: float | None = None,
    baseline_mem_kb: float | None = None,
    candidate_mem_kb: float | None = None,
    max_mem_increase_pct: float | None = None,
    baseline_size_bytes: int | None = None,
    candidate_size_bytes: int | None = None,
    max_size_increase_pct: float | None = None,
) -> ComparisonResult:
    """Compare baseline vs candidate samples and produce a statistical verdict."""
    if expect_faster_pct is not None and (
        not math.isfinite(expect_faster_pct) or expect_faster_pct <= 0.0
    ):
        raise ValueError("--expect-faster must be a positive number > 0.")

    b_mean, b_m2 = _welford(baseline_ms)
    c_mean, c_m2 = _welford(candidate_ms)
    b_sorted = sorted(baseline_ms)
    c_sorted = sorted(candidate_ms)
    b_p50_raw = percentile(b_sorted, 50.0)
    c_p50_raw = percentile(c_sorted, 50.0)

    delta_pct_raw = ((c_mean - b_mean) / b_mean * 100.0) if b_mean > 1e-12 else (ZERO_BASE_DELTA_CAP if c_mean > 1e-12 else 0.0)
    p50_delta_pct_raw = ((c_p50_raw - b_p50_raw) / b_p50_raw * 100.0) if b_p50_raw > 1e-12 else 0.0
    if b_mean <= 1e-12:
        speedup = 1.0
    elif c_mean <= 1e-12:
        speedup = SPEEDUP_CAP
    else:
        speedup = b_mean / c_mean

    delta_pct_cmp = round_half_away(delta_pct_raw, 2)

    t_stat, welch_p = welch_t_test(baseline_ms, candidate_ms)
    u_stat, mw_p = mann_whitney_u(baseline_ms, candidate_ms)

    n1, n2 = len(baseline_ms), len(candidate_ms)
    v1 = max(0.0, b_m2 / (n1 - 1)) if n1 >= 2 else 0.0
    v2 = max(0.0, c_m2 / (n2 - 1)) if n2 >= 2 else 0.0
    denom_df = n1 + n2 - 2
    if denom_df > 0:
        pooled_sd = math.sqrt(max(0.0, ((n1 - 1) * v1 + (n2 - 1) * v2) / denom_df))
    else:
        pooled_sd = 0.0
    effect_d = ((c_mean - b_mean) / pooled_sd) if pooled_sd > 1e-12 else 0.0

    # Holm-Bonferroni correction across Welch and Mann-Whitney (m = 2)
    min_p = min(welch_p, mw_p)
    significant = (min_p < alpha / 2.0) or (welch_p < alpha and mw_p < alpha)
    test_name = "Welch" if welch_p <= mw_p else "Mann-Whitney"

    mem_delta_pct: float | None = None
    if baseline_mem_kb is not None and candidate_mem_kb is not None:
        if baseline_mem_kb > 0:
            mem_delta_pct = round_half_away(
                (candidate_mem_kb - baseline_mem_kb) / baseline_mem_kb * 100.0, 2
            )
        elif candidate_mem_kb > 0:
            mem_delta_pct = ZERO_BASE_DELTA_CAP
        else:
            mem_delta_pct = 0.0

    size_delta_pct: float | None = None
    if baseline_size_bytes is not None and candidate_size_bytes is not None:
        if baseline_size_bytes > 0:
            size_delta_pct = round_half_away(
                (candidate_size_bytes - baseline_size_bytes) / baseline_size_bytes * 100.0, 2
            )
        elif candidate_size_bytes > 0:
            size_delta_pct = ZERO_BASE_DELTA_CAP
        else:
            size_delta_pct = 0.0

    # Evaluate all gates independently and combine triggered reasons
    gate_failures: list[str] = []
    if max_mem_increase_pct is not None and mem_delta_pct is not None and mem_delta_pct > max_mem_increase_pct:
        gate_failures.append(
            f"Peak RSS increased by {mem_delta_pct:+.2f}% (limit: +{max_mem_increase_pct:.1f}%)."
        )
    if max_size_increase_pct is not None and size_delta_pct is not None and size_delta_pct > max_size_increase_pct:
        gate_failures.append(
            f"Tracked artifact size increased by {size_delta_pct:+.2f}% (limit: +{max_size_increase_pct:.1f}%)."
        )

    timing_verdict = "PASS"
    timing_reason = f"Delta {delta_pct_cmp:+.2f}% is within +/-{threshold_pct:.1f}% threshold."
    if expect_faster_pct is not None:
        required_delta = -expect_faster_pct
        if delta_pct_cmp <= required_delta and significant:
            timing_verdict = "IMPROVEMENT"
            timing_reason = (
                f"Verified speedup of {-delta_pct_cmp:.2f}% "
                f"(target >= {expect_faster_pct:.1f}%, {test_name} p={min_p:.4f})."
            )
        else:
            timing_verdict = "FAILED_EXPECTATION"
            timing_reason = (
                f"Expected >= {expect_faster_pct:.1f}% statistically significant speedup, "
                f"got {delta_pct_cmp:+.2f}% ({test_name} p={min_p:.4f})."
            )
    elif delta_pct_cmp > threshold_pct:
        if significant:
            timing_verdict = "REGRESSION"
            timing_reason = (
                f"Slowdown of {delta_pct_cmp:+.2f}% exceeds +{threshold_pct:.1f}% threshold "
                f"({test_name} p={min_p:.4f})."
            )
        else:
            timing_verdict = "INCONCLUSIVE"
            timing_reason = (
                f"Observed {delta_pct_cmp:+.2f}% slowdown, but not statistically significant "
                f"({test_name} p={min_p:.4f}, alpha={alpha})."
            )
    elif delta_pct_cmp < -threshold_pct:
        if significant:
            timing_verdict = "IMPROVEMENT"
            timing_reason = (
                f"Speedup of {-delta_pct_cmp:.2f}% exceeds {threshold_pct:.1f}% threshold "
                f"({test_name} p={min_p:.4f})."
            )
        else:
            timing_verdict = "INCONCLUSIVE"
            timing_reason = (
                f"Observed {-delta_pct_cmp:.2f}% speedup, but not statistically significant "
                f"({test_name} p={min_p:.4f}, alpha={alpha})."
            )

    if gate_failures:
        verdict = "REGRESSION"
        if timing_verdict in ("REGRESSION", "FAILED_EXPECTATION"):
            gate_failures.append(timing_reason)
        reason = " ".join(gate_failures)
    else:
        verdict = timing_verdict
        reason = timing_reason

    return ComparisonResult(
        baseline_mean_ms=round_half_away(b_mean, 4),
        candidate_mean_ms=round_half_away(c_mean, 4),
        baseline_p50_ms=round_half_away(b_p50_raw, 4),
        candidate_p50_ms=round_half_away(c_p50_raw, 4),
        delta_pct=delta_pct_cmp,
        p50_delta_pct=round_half_away(p50_delta_pct_raw, 2),
        speedup=round_half_away(speedup, 3),
        welch_t=round_half_away(t_stat, 4),
        welch_p=round_half_away(welch_p, 6),
        mann_whitney_u=round_half_away(u_stat, 2),
        mann_whitney_p=round_half_away(mw_p, 6),
        effect_size_d=round_half_away(effect_d, 3),
        significant=significant,
        verdict=verdict,
        reason=reason,
        mem_delta_pct=mem_delta_pct,
        size_delta_pct=size_delta_pct,
    )


def estimate_complexity(points: list[tuple[float, float]]) -> tuple[str, float]:
    """Fit empirical (n, time_ms) pairs to O(1), O(log n), O(n), O(n log n), O(n^2), or O(n^3).

    Returns (best_label, r_squared).
    """
    valid = [(n, t) for n, t in points if math.isfinite(n) and math.isfinite(t) and n > 0 and t >= 0]
    distinct_ns = {n for n, _ in valid}
    if len(valid) < 3 or len(distinct_ns) < 3:
        return "insufficient-data", 0.0
    ys = [t for _, t in valid]
    y_mean = mean(ys)
    ss_tot = sum((y - y_mean) ** 2 for y in ys)
    if ss_tot <= 1e-12:
        return "~O(1)", 1.0

    # Check if times barely grow across >= 4x input growth
    ns = [n for n, _ in valid]
    rel_spread = (max(ys) - min(ys)) / max(y_mean, 1e-9)
    if max(ns) / min(ns) >= 4.0 and rel_spread < 0.15:
        flat_score = max(0.0, min(1.0, 1.0 - rel_spread))
        return "~O(1)", round_half_away(flat_score, 4)

    models: list[tuple[str, list[float]]] = [
        ("~O(log n)", [math.log2(n + 1.0) for n in ns]),
        ("~O(n)", [n for n in ns]),
        ("~O(n log n)", [n * math.log2(n + 1.0) for n in ns]),
        ("~O(n^2)", [n * n for n in ns]),
        ("~O(n^3)", [n * n * n for n in ns]),
    ]

    best_label = "~O(1)"
    best_r2 = 0.0
    found = False
    for label, xs in models:
        x_mean = mean(xs)
        denom = sum((x - x_mean) ** 2 for x in xs)
        if denom <= 1e-18:
            continue
        slope = sum((x - x_mean) * (y - y_mean) for x, y in zip(xs, ys, strict=True)) / denom
        if slope < 0:
            continue
        intercept = y_mean - slope * x_mean
        ss_res = sum((y - (slope * x + intercept)) ** 2 for x, y in zip(xs, ys, strict=True))
        r2 = 1.0 - (ss_res / ss_tot)
        if (not found) or (r2 > best_r2):
            found = True
            best_r2 = r2
            best_label = label

    if not found:
        return "~O(1)", 0.0
    return best_label, round_half_away(max(0.0, min(1.0, best_r2)), 4)
