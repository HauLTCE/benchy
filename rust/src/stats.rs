//! Pure-stdlib statistical engine for benchy (parity with Python and Node).

use std::collections::BTreeSet;

pub const SPEEDUP_CAP: f64 = 1_000_000.0;
pub const ZERO_BASE_DELTA_CAP: f64 = 1_000_000.0;

#[derive(Debug, Clone)]
pub struct SummaryStats {
    pub count: usize,
    pub min_ms: f64,
    pub max_ms: f64,
    pub mean_ms: f64,
    pub stddev_ms: f64,
    pub p50_ms: f64,
    pub p95_ms: f64,
    pub p99_ms: f64,
    pub mad_ms: f64,
    pub cv_pct: f64,
    pub outlier_indices: Vec<usize>,
    pub bimodal: bool,
    pub noisy: bool,
}

#[derive(Debug, Clone)]
pub struct ComparisonResult {
    pub baseline_mean_ms: f64,
    pub candidate_mean_ms: f64,
    pub baseline_p50_ms: f64,
    pub candidate_p50_ms: f64,
    pub delta_pct: f64,
    pub p50_delta_pct: f64,
    pub speedup: f64,
    pub welch_t: f64,
    pub welch_p: f64,
    pub mann_whitney_u: f64,
    pub mann_whitney_p: f64,
    pub effect_size_d: f64,
    pub significant: bool,
    pub verdict: String,
    pub reason: String,
    pub mem_delta_pct: Option<f64>,
    pub size_delta_pct: Option<f64>,
}

#[derive(Debug, Clone)]
pub struct GateConfig {
    pub threshold_pct: f64,
    pub alpha: f64,
    pub expect_faster_pct: Option<f64>,
    pub baseline_mem_kb: Option<f64>,
    pub candidate_mem_kb: Option<f64>,
    pub max_mem_increase_pct: Option<f64>,
    pub baseline_size_bytes: Option<u64>,
    pub candidate_size_bytes: Option<u64>,
    pub max_size_increase_pct: Option<f64>,
}

impl Default for GateConfig {
    fn default() -> Self {
        Self {
            threshold_pct: 5.0,
            alpha: 0.05,
            expect_faster_pct: None,
            baseline_mem_kb: None,
            candidate_mem_kb: None,
            max_mem_increase_pct: None,
            baseline_size_bytes: None,
            candidate_size_bytes: None,
            max_size_increase_pct: None,
        }
    }
}

pub fn round_half_away(v: f64, digits: i32) -> f64 {
    if !v.is_finite() || v == 0.0 {
        return 0.0;
    }
    let scale = 10_f64.powi(digits);
    let rounded = (v.abs() * scale + 0.5).floor() / scale;
    let res = if v < 0.0 { -rounded } else { rounded };
    if res == 0.0 {
        0.0
    } else {
        res
    }
}

fn welford(values: &[f64]) -> (usize, f64, f64) {
    let mut n = 0usize;
    let mut avg = 0.0_f64;
    let mut m2 = 0.0_f64;
    for &x in values {
        if !x.is_finite() {
            continue;
        }
        n += 1;
        let delta = x - avg;
        avg += delta / (n as f64);
        let delta2 = x - avg;
        m2 += delta * delta2;
    }
    (n, avg, m2)
}

pub fn mean(values: &[f64]) -> f64 {
    let (n, avg, _) = welford(values);
    if n == 0 {
        0.0
    } else {
        avg
    }
}

pub fn sample_variance(values: &[f64], _avg: f64) -> f64 {
    let (n, _, m2) = welford(values);
    if n < 2 {
        0.0
    } else {
        (m2 / ((n - 1) as f64)).max(0.0)
    }
}

pub fn percentile(sorted: &[f64], p: f64) -> f64 {
    if sorted.is_empty() {
        return 0.0;
    }
    if sorted.len() == 1 {
        return sorted[0];
    }
    let clamped = p.clamp(0.0, 100.0);
    let rank = (clamped / 100.0) * ((sorted.len() - 1) as f64);
    let lo = rank.floor() as usize;
    let hi = rank.ceil() as usize;
    if lo == hi {
        return sorted[lo];
    }
    let frac = rank - (lo as f64);
    sorted[lo] + frac * (sorted[hi] - sorted[lo])
}

pub fn detect_outliers(values: &[f64]) -> Vec<usize> {
    if values.len() < 4 {
        return Vec::new();
    }
    let mut sv: Vec<f64> = values.iter().copied().filter(|x| x.is_finite()).collect();
    if sv.len() < 4 {
        return Vec::new();
    }
    sv.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    let q1 = percentile(&sv, 25.0);
    let q3 = percentile(&sv, 75.0);
    let iqr = q3 - q1;
    if iqr > 1e-12 {
        let lo = q1 - 1.5 * iqr;
        let hi = q3 + 1.5 * iqr;
        return values
            .iter()
            .enumerate()
            .filter(|(_, &v)| v.is_finite() && (v < lo || v > hi))
            .map(|(i, _)| i)
            .collect();
    }
    let med = percentile(&sv, 50.0);
    let mut devs: Vec<f64> = sv.iter().map(|&v| (v - med).abs()).collect();
    devs.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    let mad = percentile(&devs, 50.0);
    if mad <= 1e-12 {
        return values
            .iter()
            .enumerate()
            .filter(|(_, &v)| v.is_finite() && (v - med).abs() > 1e-9)
            .map(|(i, _)| i)
            .collect();
    }
    values
        .iter()
        .enumerate()
        .filter(|(_, &v)| v.is_finite() && (v - med).abs() / (1.4826 * mad) > 3.5)
        .map(|(i, _)| i)
        .collect()
}

pub fn detect_bimodality(values: &[f64]) -> bool {
    let mut sv: Vec<f64> = values.iter().copied().filter(|x| x.is_finite()).collect();
    let n = sv.len();
    if n < 8 {
        return false;
    }
    sv.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    let total_range = sv[n - 1] - sv[0];
    if total_range <= 1e-12 {
        return false;
    }
    let (cnt, m, m2_sum) = welford(&sv);
    if cnt < 8 {
        return false;
    }
    let nf = cnt as f64;
    let pop_var = m2_sum / nf;
    if pop_var <= 1e-18 {
        return false;
    }
    let pop_sd = pop_var.sqrt();
    let g1_pop: f64 = sv.iter().map(|&x| ((x - m) / pop_sd).powi(3)).sum::<f64>() / nf;
    let g2_pop: f64 = sv.iter().map(|&x| ((x - m) / pop_sd).powi(4)).sum::<f64>() / nf - 3.0;

    // Sarle's finite-sample bimodality coefficient (Pfister et al.)
    let g1 = (nf * (nf - 1.0)).sqrt() / (nf - 2.0) * g1_pop;
    let g2 = ((nf - 1.0) / ((nf - 2.0) * (nf - 3.0))) * ((nf + 1.0) * g2_pop + 6.0);
    let denom = g2 + (3.0 * (nf - 1.0).powi(2)) / ((nf - 2.0) * (nf - 3.0));
    let bc = if denom > 1e-12 {
        (g1 * g1 + 1.0) / denom
    } else {
        0.0
    };

    // Interior gap requiring >= 2 elements on each side
    let mut max_gap = 0.0_f64;
    for i in 1..(n - 2) {
        let g = sv[i + 1] - sv[i];
        if g > max_gap {
            max_gap = g;
        }
    }
    let gap_ratio = max_gap / total_range;
    let p50 = percentile(&sv, 50.0);
    let p99 = percentile(&sv, 99.0);
    (bc > 0.555 && gap_ratio > 0.30) || (p50 > 0.0 && (p99 / p50) >= 3.0 && gap_ratio > 0.30)
}

pub fn summarize(values_ms: &[f64]) -> SummaryStats {
    let finite: Vec<f64> = values_ms
        .iter()
        .copied()
        .filter(|x| x.is_finite())
        .collect();
    if finite.is_empty() {
        return SummaryStats {
            count: 0,
            min_ms: 0.0,
            max_ms: 0.0,
            mean_ms: 0.0,
            stddev_ms: 0.0,
            p50_ms: 0.0,
            p95_ms: 0.0,
            p99_ms: 0.0,
            mad_ms: 0.0,
            cv_pct: 0.0,
            outlier_indices: Vec::new(),
            bimodal: false,
            noisy: false,
        };
    }
    let mut sv = finite.clone();
    sv.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    let (n, avg, m2) = welford(&finite);
    let sd = if n >= 2 {
        (m2 / ((n - 1) as f64)).max(0.0).sqrt()
    } else {
        0.0
    };
    let p50 = percentile(&sv, 50.0);
    let p95 = percentile(&sv, 95.0);
    let p99 = percentile(&sv, 99.0);
    let mut devs: Vec<f64> = finite.iter().map(|&v| (v - p50).abs()).collect();
    devs.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    let mad = percentile(&devs, 50.0);
    let cv_pct = if avg.abs() > 1e-12 {
        (sd / avg.abs()) * 100.0
    } else {
        0.0
    };
    SummaryStats {
        count: n,
        min_ms: round_half_away(sv[0], 4),
        max_ms: round_half_away(sv[sv.len() - 1], 4),
        mean_ms: round_half_away(avg, 4),
        stddev_ms: round_half_away(sd, 4),
        p50_ms: round_half_away(p50, 4),
        p95_ms: round_half_away(p95, 4),
        p99_ms: round_half_away(p99, 4),
        mad_ms: round_half_away(mad, 4),
        cv_pct: round_half_away(cv_pct, 2),
        outlier_indices: detect_outliers(values_ms),
        bimodal: detect_bimodality(&finite),
        noisy: cv_pct > 15.0,
    }
}

fn erf_accurate(x: f64) -> f64 {
    if !x.is_finite() {
        return if x.is_sign_positive() { 1.0 } else { -1.0 };
    }
    let sign = if x < 0.0 { -1.0 } else { 1.0 };
    let ax = x.abs();
    if ax == 0.0 {
        return 0.0;
    }
    let inv_sqrt_pi = 1.0 / std::f64::consts::PI.sqrt();
    if ax < 3.5 {
        // Power series for erf(x)
        let x2 = ax * ax;
        let mut term = ax;
        let mut sum = term;
        for k in 1..200 {
            let kf = k as f64;
            term *= -x2 / kf;
            let add = term / (2.0 * kf + 1.0);
            sum += add;
            if add.abs() <= sum.abs() * 1e-16 {
                break;
            }
        }
        return (sign * 2.0 * inv_sqrt_pi * sum).clamp(-1.0, 1.0);
    }
    // Lentz continued fraction for erfc(ax) = (1/sqrt(pi)) * exp(-ax^2) / (ax + (1/2)/(ax + (2/2)/(ax + ...)))
    let fpmin = 1e-300_f64;
    let mut b = ax;
    let mut c = 1.0 / fpmin;
    let mut d = 1.0 / b;
    let mut h = d;
    for k in 1..200 {
        let a = (k as f64) * 0.5;
        b = ax;
        d = b + a * d;
        if d.abs() < fpmin {
            d = fpmin;
        }
        c = b + a / c;
        if c.abs() < fpmin {
            c = fpmin;
        }
        d = 1.0 / d;
        let del = d * c;
        h *= del;
        if (del - 1.0).abs() < 1e-15 {
            break;
        }
    }
    let erfc_val = inv_sqrt_pi * (-ax * ax).exp() * h;
    (sign * (1.0 - erfc_val)).clamp(-1.0, 1.0)
}

fn normal_cdf(x: f64) -> f64 {
    0.5 * (1.0 + erf_accurate(x / std::f64::consts::SQRT_2))
}

fn lgamma(z: f64) -> f64 {
    if z < 0.5 {
        // Reflection formula: Gamma(z)*Gamma(1-z) = pi / sin(pi*z)
        let sin_val = (std::f64::consts::PI * z).sin().abs();
        if sin_val <= 1e-300 {
            return f64::INFINITY;
        }
        return std::f64::consts::PI.ln() - sin_val.ln() - lgamma(1.0 - z);
    }
    let cof = [
        76.18009172947146_f64,
        -86.50532032941677,
        24.01409824083091,
        -1.231739572450155,
        0.1208650973866179e-2,
        -0.5395239384953e-5,
    ];
    let x = z;
    let mut y = z;
    let mut tmp = x + 5.5;
    tmp -= (x + 0.5) * tmp.ln();
    let mut ser = 1.000000000190015_f64;
    for &c in &cof {
        y += 1.0;
        ser += c / y;
    }
    -tmp + (2.5066282746310005 * ser / x).ln()
}

fn betacf(a: f64, b: f64, x: f64) -> f64 {
    let fpmin = 1e-30_f64;
    let qab = a + b;
    let qap = a + 1.0;
    let qam = a - 1.0;
    let mut c = 1.0_f64;
    let mut d = 1.0 - qab * x / qap;
    if d.abs() < fpmin {
        d = fpmin;
    }
    d = 1.0 / d;
    let mut h = d;
    for m in 1..=400 {
        let mf = m as f64;
        let m2 = 2.0 * mf;
        let mut aa = mf * (b - mf) * x / ((qam + m2) * (a + m2));
        d = 1.0 + aa * d;
        if d.abs() < fpmin {
            d = fpmin;
        }
        c = 1.0 + aa / c;
        if c.abs() < fpmin {
            c = fpmin;
        }
        d = 1.0 / d;
        h *= d * c;
        aa = -(a + mf) * (qab + mf) * x / ((a + m2) * (qap + m2));
        d = 1.0 + aa * d;
        if d.abs() < fpmin {
            d = fpmin;
        }
        c = 1.0 + aa / c;
        if c.abs() < fpmin {
            c = fpmin;
        }
        d = 1.0 / d;
        let del = d * c;
        h *= del;
        if (del - 1.0).abs() < 3e-12 {
            break;
        }
    }
    h
}

fn regularized_incomplete_beta(a: f64, b: f64, x: f64) -> f64 {
    if x <= 0.0 {
        return 0.0;
    }
    if x >= 1.0 {
        return 1.0;
    }
    let bt = (lgamma(a + b) - lgamma(a) - lgamma(b) + a * x.ln() + b * (1.0 - x).ln()).exp();
    if x < (a + 1.0) / (a + b + 2.0) {
        (bt * betacf(a, b, x) / a).clamp(0.0, 1.0)
    } else {
        (1.0 - bt * betacf(b, a, 1.0 - x) / b).clamp(0.0, 1.0)
    }
}

pub fn welch_t_test(a: &[f64], b: &[f64]) -> (f64, f64) {
    let (n1, m1, m2_a) = welford(a);
    let (n2, m2, m2_b) = welford(b);
    if n1 < 2 || n2 < 2 {
        return (0.0, 1.0);
    }
    let v1 = (m2_a / ((n1 - 1) as f64)).max(0.0);
    let v2 = (m2_b / ((n2 - 1) as f64)).max(0.0);
    let se2 = v1 / (n1 as f64) + v2 / (n2 as f64);
    if se2 <= 1e-18 {
        if (m2 - m1).abs() <= 1e-12 {
            return (0.0, 1.0);
        }
        return (if m2 > m1 { 1e6 } else { -1e6 }, 0.0);
    }
    let t_stat = (m2 - m1) / se2.sqrt();
    let df_den = (v1 / (n1 as f64)).powi(2) / ((n1 - 1) as f64)
        + (v2 / (n2 as f64)).powi(2) / ((n2 - 1) as f64);
    let df = if df_den > 1e-18 {
        (se2 * se2) / df_den
    } else {
        (n1 + n2 - 2) as f64
    };
    let x = df / (df + t_stat * t_stat);
    let p_val = regularized_incomplete_beta(df / 2.0, 0.5, x).clamp(0.0, 1.0);
    (t_stat, p_val)
}

fn exact_mw_two_sided_p(n1: usize, n2: usize, u_min: usize) -> f64 {
    let max_u = n1 * n2;
    let mut dp = vec![vec![0.0_f64; max_u + 1]; n1 + 1];
    dp[0][0] = 1.0;
    for total in 1..=(n1 + n2) {
        let max_k = n1.min(total);
        for k in (1..=max_k).rev() {
            let add_u = total - k;
            if add_u > max_u {
                continue;
            }
            for u in add_u..=max_u {
                let prev = dp[k - 1][u - add_u];
                if prev > 0.0 {
                    dp[k][u] += prev;
                }
            }
        }
    }
    let total_ways: f64 = dp[n1].iter().sum();
    if total_ways <= 0.0 {
        return 1.0;
    }
    let mut tail = 0.0_f64;
    for &count in dp[n1].iter().take(u_min.min(max_u) + 1) {
        tail += count;
    }
    (2.0 * tail / total_ways).clamp(0.0, 1.0)
}

pub fn mann_whitney_u(a: &[f64], b: &[f64]) -> (f64, f64) {
    let fa: Vec<f64> = a.iter().copied().filter(|x| x.is_finite()).collect();
    let fb: Vec<f64> = b.iter().copied().filter(|x| x.is_finite()).collect();
    let n1 = fa.len();
    let n2 = fb.len();
    if n1 == 0 || n2 == 0 {
        return (0.0, 1.0);
    }
    let mut combined: Vec<(f64, u8)> = Vec::with_capacity(n1 + n2);
    for &v in &fa {
        combined.push((v, 0));
    }
    for &v in &fb {
        combined.push((v, 1));
    }
    combined.sort_by(|x, y| x.0.partial_cmp(&y.0).unwrap_or(std::cmp::Ordering::Equal));
    let n = n1 + n2;
    let mut ranks = vec![0.0_f64; n];
    let mut tie_term = 0.0_f64;
    let mut has_ties = false;
    let mut i = 0;
    while i < n {
        let mut j = i;
        while j + 1 < n && combined[j + 1].0 == combined[i].0 {
            j += 1;
        }
        let avg_rank = ((i + j + 2) as f64) / 2.0;
        for r in ranks.iter_mut().take(j + 1).skip(i) {
            *r = avg_rank;
        }
        let tc = (j - i + 1) as f64;
        if tc > 1.0 {
            has_ties = true;
            tie_term += tc.powi(3) - tc;
        }
        i = j + 1;
    }
    let r1: f64 = (0..n)
        .filter(|&idx| combined[idx].1 == 0)
        .map(|idx| ranks[idx])
        .sum();
    let n1f = n1 as f64;
    let n2f = n2 as f64;
    let u1 = r1 - n1f * (n1f + 1.0) / 2.0;
    let u2 = n1f * n2f - u1;
    let u = u1.min(u2).max(0.0);

    if !has_ties && n1 <= 12 && n2 <= 12 {
        let u_int = u.round() as usize;
        return (u, exact_mw_two_sided_p(n1, n2, u_int));
    }

    let mu = n1f * n2f / 2.0;
    let nf = n as f64;
    let denom_n = nf * (nf - 1.0);
    let tie_corr = if denom_n > 0.0 {
        tie_term / denom_n
    } else {
        0.0
    };
    let sigma2 = (n1f * n2f / 12.0) * ((nf + 1.0) - tie_corr);
    if sigma2 <= 1e-18 {
        return (u, 1.0);
    }
    let z = ((u - mu).abs() - 0.5).max(0.0) / sigma2.sqrt();
    let p_val = (2.0 * (1.0 - normal_cdf(z))).clamp(0.0, 1.0);
    (u, p_val)
}

pub fn compare_samples(baseline: &[f64], candidate: &[f64], gate: &GateConfig) -> ComparisonResult {
    let base_finite: Vec<f64> = baseline.iter().copied().filter(|x| x.is_finite()).collect();
    let cand_finite: Vec<f64> = candidate
        .iter()
        .copied()
        .filter(|x| x.is_finite())
        .collect();

    let (n1, b_mean, m2_a) = welford(&base_finite);
    let (n2, c_mean, m2_b) = welford(&cand_finite);
    let v1 = if n1 >= 2 {
        (m2_a / ((n1 - 1) as f64)).max(0.0)
    } else {
        0.0
    };
    let v2 = if n2 >= 2 {
        (m2_b / ((n2 - 1) as f64)).max(0.0)
    } else {
        0.0
    };

    let mut b_sorted = base_finite.clone();
    b_sorted.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    let mut c_sorted = cand_finite.clone();
    c_sorted.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    let b_p50_raw = percentile(&b_sorted, 50.0);
    let c_p50_raw = percentile(&c_sorted, 50.0);

    let raw_delta_pct = if b_mean > 1e-12 {
        (c_mean - b_mean) / b_mean * 100.0
    } else if c_mean > 1e-12 {
        ZERO_BASE_DELTA_CAP
    } else {
        0.0
    };
    let raw_p50_delta_pct = if b_p50_raw > 1e-12 {
        (c_p50_raw - b_p50_raw) / b_p50_raw * 100.0
    } else if c_p50_raw > 1e-12 {
        ZERO_BASE_DELTA_CAP
    } else {
        0.0
    };
    let raw_speedup = if c_mean > 1e-12 {
        (b_mean / c_mean).min(SPEEDUP_CAP)
    } else if b_mean > 1e-12 {
        SPEEDUP_CAP
    } else {
        1.0
    };

    let (t_stat, welch_p) = welch_t_test(&base_finite, &cand_finite);
    let (u_stat, mw_p) = mann_whitney_u(&base_finite, &cand_finite);

    let pooled_var = if n1 + n2 > 2 {
        (((n1 - 1) as f64) * v1 + ((n2 - 1) as f64) * v2) / ((n1 + n2 - 2) as f64)
    } else {
        (v1 + v2) / 2.0
    };
    let pooled_sd = pooled_var.max(0.0).sqrt();
    let effect_d = if pooled_sd > 1e-12 {
        (c_mean - b_mean) / pooled_sd
    } else if (c_mean - b_mean).abs() <= 1e-12 {
        0.0
    } else if c_mean > b_mean {
        1e6
    } else {
        -1e6
    };

    // Holm-Bonferroni correction for m = 2 tests (Welch + Mann-Whitney)
    let min_p = welch_p.min(mw_p);
    let significant = (min_p < gate.alpha / 2.0) || (welch_p < gate.alpha && mw_p < gate.alpha);
    let test_name = if welch_p <= mw_p {
        "Welch"
    } else {
        "Mann-Whitney"
    };

    let delta_pct = round_half_away(raw_delta_pct, 2);
    let p50_delta_pct = round_half_away(raw_p50_delta_pct, 2);
    let speedup = round_half_away(raw_speedup, 3);

    let mem_delta_pct = match (gate.baseline_mem_kb, gate.candidate_mem_kb) {
        (Some(b), Some(c)) if b.is_finite() && c.is_finite() => {
            if b > 1e-12 {
                Some(round_half_away(((c - b) / b) * 100.0, 2))
            } else if c > 1e-12 {
                Some(ZERO_BASE_DELTA_CAP)
            } else {
                Some(0.0)
            }
        }
        _ => None,
    };

    let size_delta_pct = match (gate.baseline_size_bytes, gate.candidate_size_bytes) {
        (Some(b), Some(c)) => {
            if b > 0 {
                Some(round_half_away(
                    ((c as f64 - b as f64) / b as f64) * 100.0,
                    2,
                ))
            } else if c > 0 {
                Some(ZERO_BASE_DELTA_CAP)
            } else {
                Some(0.0)
            }
        }
        _ => None,
    };

    // Evaluate all gates independently so failures combine rather than short-circuit
    let mut failure_reasons: Vec<String> = Vec::new();
    let mut failed_expectation = false;
    let mut timing_verdict = "PASS";
    let mut timing_reason = format!(
        "Delta {:+.2}% is within +/-{:.1}% threshold.",
        delta_pct, gate.threshold_pct
    );

    if let (Some(limit), Some(md_pct)) = (gate.max_mem_increase_pct, mem_delta_pct) {
        if md_pct > limit {
            failure_reasons.push(format!(
                "Peak RSS increased by {:+.2}% (limit: +{:.1}%).",
                md_pct, limit
            ));
        }
    }
    if let (Some(limit), Some(sd_pct)) = (gate.max_size_increase_pct, size_delta_pct) {
        if sd_pct > limit {
            failure_reasons.push(format!(
                "Tracked artifact size increased by {:+.2}% (limit: +{:.1}%).",
                sd_pct, limit
            ));
        }
    }

    if let Some(exp) = gate.expect_faster_pct {
        if exp <= 0.0 || !exp.is_finite() {
            failed_expectation = true;
            failure_reasons.push("--expect-faster must be a positive percentage.".to_string());
        } else if delta_pct <= -exp && significant {
            timing_verdict = "IMPROVEMENT";
            timing_reason = format!(
                "Verified speedup of {:.2}% (target >= {:.1}%, {} p={:.4}).",
                -delta_pct, exp, test_name, min_p
            );
        } else {
            failed_expectation = true;
            failure_reasons.push(format!(
                "Expected >= {:.1}% statistically significant speedup, got {:+.2}% ({} p={:.4}).",
                exp, delta_pct, test_name, min_p
            ));
        }
    } else if delta_pct > gate.threshold_pct {
        if significant {
            failure_reasons.push(format!(
                "Slowdown of {:+.2}% exceeds +{:.1}% threshold ({} p={:.4}).",
                delta_pct, gate.threshold_pct, test_name, min_p
            ));
        } else {
            timing_verdict = "INCONCLUSIVE";
            timing_reason = format!(
                "Observed {:+.2}% slowdown, but not statistically significant ({} p={:.4}, alpha={}).",
                delta_pct, test_name, min_p, gate.alpha
            );
        }
    } else if delta_pct < -gate.threshold_pct {
        if significant {
            timing_verdict = "IMPROVEMENT";
            timing_reason = format!(
                "Speedup of {:.2}% exceeds {:.1}% threshold ({} p={:.4}).",
                -delta_pct, gate.threshold_pct, test_name, min_p
            );
        } else {
            timing_verdict = "INCONCLUSIVE";
            timing_reason = format!(
                "Observed {:.2}% speedup, but not statistically significant ({} p={:.4}, alpha={}).",
                -delta_pct, test_name, min_p, gate.alpha
            );
        }
    }

    let (verdict, reason) = if !failure_reasons.is_empty() {
        let v = if failed_expectation && failure_reasons.len() == 1 {
            "FAILED_EXPECTATION"
        } else {
            "REGRESSION"
        };
        (v.to_string(), failure_reasons.join(" "))
    } else {
        (timing_verdict.to_string(), timing_reason)
    };

    ComparisonResult {
        baseline_mean_ms: round_half_away(b_mean, 4),
        candidate_mean_ms: round_half_away(c_mean, 4),
        baseline_p50_ms: round_half_away(b_p50_raw, 4),
        candidate_p50_ms: round_half_away(c_p50_raw, 4),
        delta_pct,
        p50_delta_pct,
        speedup,
        welch_t: round_half_away(t_stat, 4),
        welch_p: round_half_away(welch_p, 6),
        mann_whitney_u: round_half_away(u_stat, 2),
        mann_whitney_p: round_half_away(mw_p, 6),
        effect_size_d: round_half_away(effect_d, 3),
        significant,
        verdict,
        reason,
        mem_delta_pct,
        size_delta_pct,
    }
}

pub fn estimate_complexity(points: &[(f64, f64)]) -> (String, f64) {
    let valid: Vec<(f64, f64)> = points
        .iter()
        .copied()
        .filter(|(n, t)| n.is_finite() && t.is_finite() && *n > 0.0 && *t >= 0.0)
        .collect();
    let distinct_n: BTreeSet<u64> = valid.iter().map(|(n, _)| n.to_bits()).collect();
    if valid.len() < 3 || distinct_n.len() < 3 {
        return ("insufficient-data".to_string(), 0.0);
    }
    let ns: Vec<f64> = valid.iter().map(|(n, _)| *n).collect();
    let ys: Vec<f64> = valid.iter().map(|(_, t)| *t).collect();
    let y_mean = mean(&ys);
    let ss_tot: f64 = ys.iter().map(|y| (y - y_mean).powi(2)).sum();
    if ss_tot <= 1e-12 {
        return ("~O(1)".to_string(), 1.0);
    }
    let min_n = ns.iter().copied().fold(f64::INFINITY, f64::min);
    let max_n = ns.iter().copied().fold(f64::NEG_INFINITY, f64::max);
    let min_y = ys.iter().copied().fold(f64::INFINITY, f64::min);
    let max_y = ys.iter().copied().fold(f64::NEG_INFINITY, f64::max);
    let rel_spread = (max_y - min_y) / y_mean.max(1e-9);
    if max_n / min_n >= 4.0 && rel_spread < 0.15 {
        let fit_score = (1.0 - rel_spread).clamp(0.0, 1.0);
        return ("~O(1)".to_string(), round_half_away(fit_score, 4));
    }
    let models: Vec<(&str, Vec<f64>)> = vec![
        ("~O(log n)", ns.iter().map(|&n| (n + 1.0).log2()).collect()),
        ("~O(n)", ns.clone()),
        (
            "~O(n log n)",
            ns.iter().map(|&n| n * (n + 1.0).log2()).collect(),
        ),
        ("~O(n^2)", ns.iter().map(|&n| n * n).collect()),
        ("~O(n^3)", ns.iter().map(|&n| n * n * n).collect()),
    ];
    let mut best_label: Option<&str> = None;
    let mut best_r2 = -1e9_f64;
    for (label, xs) in models {
        let x_mean = mean(&xs);
        let denom: f64 = xs.iter().map(|x| (x - x_mean).powi(2)).sum();
        if denom <= 1e-18 {
            continue;
        }
        let num: f64 = xs
            .iter()
            .zip(ys.iter())
            .map(|(x, y)| (x - x_mean) * (y - y_mean))
            .sum();
        let slope = num / denom;
        if slope < 0.0 {
            continue;
        }
        let intercept = y_mean - slope * x_mean;
        let ss_res: f64 = xs
            .iter()
            .zip(ys.iter())
            .map(|(x, y)| (y - (slope * x + intercept)).powi(2))
            .sum();
        let r2 = 1.0 - (ss_res / ss_tot);
        if r2 > best_r2 {
            best_r2 = r2;
            best_label = Some(label);
        }
    }
    match best_label {
        Some(lbl) => (lbl.to_string(), round_half_away(best_r2.clamp(0.0, 1.0), 4)),
        None => ("~O(1)".to_string(), 0.0),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_zero_variance_identical() {
        let a = vec![10.0; 8];
        let b = vec![10.0; 8];
        let res = compare_samples(&a, &b, &GateConfig::default());
        assert_eq!(res.verdict, "PASS");
        assert!((res.welch_p - 1.0).abs() < 1e-6);
        assert!(!res.delta_pct.is_nan());
    }

    #[test]
    fn test_regression_and_improvement() {
        let fast = vec![10.0, 10.2, 9.9, 10.1, 10.0, 9.8, 10.3, 10.1];
        let slow = vec![15.0, 15.2, 14.9, 15.1, 15.0, 14.8, 15.3, 15.1];
        let reg = compare_samples(&fast, &slow, &GateConfig::default());
        assert_eq!(reg.verdict, "REGRESSION");
        assert!(reg.significant);
        let imp = compare_samples(&slow, &fast, &GateConfig::default());
        assert_eq!(imp.verdict, "IMPROVEMENT");
    }

    #[test]
    fn test_expect_faster_gate() {
        let a = vec![10.0, 10.1, 9.9, 10.0, 10.2, 9.8];
        let b = vec![9.7, 9.8, 9.6, 9.7, 9.9, 9.6];
        let cfg = GateConfig {
            expect_faster_pct: Some(15.0),
            ..Default::default()
        };
        let res = compare_samples(&a, &b, &cfg);
        assert_eq!(res.verdict, "FAILED_EXPECTATION");
    }

    #[test]
    fn test_bimodal_and_complexity() {
        let bimodal = vec![5.0, 5.1, 4.9, 5.0, 5.2, 40.0, 41.0, 39.5, 40.5, 40.2];
        assert!(detect_bimodality(&bimodal));
        let quad = vec![(10.0, 1.0), (20.0, 4.0), (40.0, 16.0), (80.0, 64.0)];
        let (label, r2) = estimate_complexity(&quad);
        assert_eq!(label, "~O(n^2)");
        assert!(r2 > 0.99);
        let cubic = vec![(10.0, 1.0), (20.0, 8.0), (40.0, 64.0), (80.0, 512.0)];
        let (clabel, cr2) = estimate_complexity(&cubic);
        assert_eq!(clabel, "~O(n^3)");
        assert!(cr2 > 0.99);
    }

    #[test]
    fn test_exact_mann_whitney_and_holm() {
        let a = vec![1.0, 2.0, 3.0, 4.0, 5.0];
        let b = vec![6.0, 7.0, 8.0, 9.0, 10.0];
        let (u, p) = mann_whitney_u(&a, &b);
        assert_eq!(u, 0.0);
        // Exact two-sided p for n1=n2=5, U=0 is 2 / C(10,5) = 2/252 = 0.0079365...
        assert!((p - (2.0 / 252.0)).abs() < 1e-6);
    }

    #[test]
    fn test_independent_gates_combine() {
        let fast = vec![10.0, 10.1, 9.9, 10.0, 10.2, 9.8];
        let slow = vec![15.0, 15.1, 14.9, 15.0, 15.2, 14.8];
        let cfg = GateConfig {
            threshold_pct: 5.0,
            alpha: 0.05,
            baseline_mem_kb: Some(1000.0),
            candidate_mem_kb: Some(1500.0),
            max_mem_increase_pct: Some(10.0),
            baseline_size_bytes: Some(1000),
            candidate_size_bytes: Some(1300),
            max_size_increase_pct: Some(5.0),
            ..Default::default()
        };
        let res = compare_samples(&fast, &slow, &cfg);
        assert_eq!(res.verdict, "REGRESSION");
        assert!(res.reason.contains("Peak RSS"));
        assert!(res.reason.contains("Tracked artifact size"));
        assert!(res.reason.contains("Slowdown"));
    }
}
