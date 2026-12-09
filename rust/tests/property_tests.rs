#![allow(dead_code)]

//! Property-based, boundary, and adversarial fuzz tests for Rust benchy.

#[path = "../src/doctor.rs"]
mod doctor;
#[path = "../src/git_ops.rs"]
mod git_ops;
#[path = "../src/json.rs"]
mod json;
#[path = "../src/reporter.rs"]
mod reporter;
#[path = "../src/runner.rs"]
mod runner;
#[path = "../src/stats.rs"]
mod stats;

use json::parse_json;
use reporter::{
    export_csv, format_compare_markdown, format_run_markdown, render_svg_badge, sparkline,
};
use runner::{validate_metric_regex, SimpleRegex};
use stats::{
    compare_samples, detect_bimodality, detect_outliers, estimate_complexity, mann_whitney_u, mean,
    percentile, round_half_away, sample_variance, summarize, welch_t_test, GateConfig, SPEEDUP_CAP,
    ZERO_BASE_DELTA_CAP,
};

macro_rules! round_tests {
    ($($name:ident => ($v:expr, $d:expr)),* $(,)?) => {
        $(
            #[test]
            fn $name() {
                let v: f64 = $v;
                let r = round_half_away(v, $d);
                assert!(r.is_finite());
                if !v.is_finite() || v == 0.0 {
                    assert_eq!(r, 0.0);
                } else if v > 0.0 {
                    assert!(r >= 0.0);
                } else {
                    assert!(r <= 0.0);
                }
            }
        )*
    };
}

round_tests!(
    round_01 => (0.0, 0), round_02 => (-0.0, 2), round_03 => (0.5, 0), round_04 => (-0.5, 0),
    round_05 => (1.5, 0), round_06 => (-1.5, 0), round_07 => (2.5, 0), round_08 => (-2.5, 0),
    round_09 => (0.125, 2), round_10 => (-0.125, 2), round_11 => (1e-9, 4), round_12 => (-1e-9, 4),
    round_13 => (1234.56789, 0), round_14 => (1234.56789, 1), round_15 => (1234.56789, 2),
    round_16 => (1234.56789, 4), round_17 => (-1234.56789, 2), round_18 => (-1234.56789, 4),
    round_19 => (f64::NAN, 2), round_20 => (f64::INFINITY, 2), round_21 => (f64::NEG_INFINITY, 2),
    round_22 => (3.5, 0), round_23 => (-3.5, 0), round_24 => (99.995, 2), round_25 => (-99.995, 2),
    round_26 => (0.0005, 3), round_27 => (-0.0005, 3), round_28 => (1e6 + 0.5, 0), round_29 => (1e-6, 6),
    round_30 => (-1e-6, 6),
);

macro_rules! percentile_tests {
    ($($name:ident => $p:expr),* $(,)?) => {
        $(
            #[test]
            fn $name() {
                let sv = [-10.0, -5.0, 0.0, 5.0, 10.0, 20.0];
                let r = percentile(&sv, $p);
                assert!(r.is_finite());
                assert!(r >= sv[0] && r <= sv[sv.len() - 1]);
            }
        )*
    };
}

percentile_tests!(
    pct_01 => -100.0, pct_02 => -1.0, pct_03 => 0.0, pct_04 => 1.0, pct_05 => 5.0,
    pct_06 => 10.0, pct_07 => 15.0, pct_08 => 20.0, pct_09 => 25.0, pct_10 => 33.3,
    pct_11 => 40.0, pct_12 => 50.0, pct_13 => 60.0, pct_14 => 66.7, pct_15 => 75.0,
    pct_16 => 80.0, pct_17 => 90.0, pct_18 => 95.0, pct_19 => 99.0, pct_20 => 99.9,
    pct_21 => 100.0, pct_22 => 101.0, pct_23 => 200.0, pct_24 => 500.0, pct_25 => -0.001,
);

macro_rules! welford_tests {
    ($($name:ident => ($off:expr, $sc:expr, $n:expr)),* $(,)?) => {
        $(
            #[test]
            fn $name() {
                let vals: Vec<f64> = (0..$n).map(|i| $off + $sc * (i as f64)).collect();
                let exp_mean = $off + $sc * (($n - 1) as f64) / 2.0;
                assert!((mean(&vals) - exp_mean).abs() <= (exp_mean.abs() * 1e-9).max(1e-6));
                let v = sample_variance(&vals, 0.0);
                assert!(v >= 0.0);
                if $n >= 2 {
                    let nf = $n as f64;
                    let exp_var = ($sc * $sc) * nf * (nf + 1.0) / 12.0;
                    assert!((v - exp_var).abs() <= (exp_var.abs() * 1e-6).max(1e-6));
                }
            }
        )*
    };
}

welford_tests!(
    welf_01 => (0.0, 1.0, 1), welf_02 => (0.0, 1.0, 2), welf_03 => (0.0, 1.0, 5), welf_04 => (0.0, 1.0, 12),
    welf_05 => (1e6, 1.0, 2), welf_06 => (1e6, 1.0, 5), welf_07 => (1e6, 1.0, 12),
    welf_08 => (1e9, 1.0, 2), welf_09 => (1e9, 1.0, 5), welf_10 => (1e9, 1.0, 12),
    welf_11 => (-1e6, 0.01, 2), welf_12 => (-1e6, 0.01, 5), welf_13 => (-1e6, 0.01, 12),
    welf_14 => (0.0, 100.0, 2), welf_15 => (0.0, 100.0, 5), welf_16 => (0.0, 100.0, 12),
    welf_17 => (1e9, 0.01, 5), welf_18 => (1e9, 100.0, 5), welf_19 => (-1e9, 1.0, 5),
    welf_20 => (42.5, 0.0, 8),
);

macro_rules! stat_sym_tests {
    ($($name:ident => ($a:expr, $b:expr)),* $(,)?) => {
        $(
            #[test]
            fn $name() {
                let a = $a;
                let b = $b;
                let (t1, p1) = welch_t_test(&a, &b);
                let (t2, p2) = welch_t_test(&b, &a);
                assert!(t1.is_finite() && p1.is_finite());
                assert!((t1 + t2).abs() < 1e-9);
                assert!((p1 - p2).abs() < 1e-9);
                assert!((0.0..=1.0).contains(&p1));

                let (u1, mp1) = mann_whitney_u(&a, &b);
                let (u2, mp2) = mann_whitney_u(&b, &a);
                assert!((u1 - u2).abs() < 1e-9);
                assert!((mp1 - mp2).abs() < 1e-9);
                assert!((0.0..=1.0).contains(&mp1));
            }
        )*
    };
}

stat_sym_tests!(
    sym_01 => ([1.0, 2.0, 3.0], [4.0, 5.0, 6.0]),
    sym_02 => ([1.0, 1.0, 1.0, 1.0], [1.0, 1.0, 1.0, 1.0]),
    sym_03 => ([1.0, 1.0, 1.0, 1.0], [2.0, 2.0, 2.0, 2.0]),
    sym_04 => ([10.0, 10.2, 9.8, 10.1, 9.9], [10.0, 10.1, 9.9, 10.2, 9.8]),
    sym_05 => ([1.0, 2.0, 2.0, 3.0, 3.0, 4.0], [2.0, 3.0, 3.0, 4.0, 5.0, 6.0]),
    sym_06 => ([5.0, 5.1, 5.2, 5.3, 5.4, 5.5], [15.0, 15.1, 15.2, 15.3, 15.4, 15.5]),
    sym_07 => ([100.0, 101.0, 99.0, 100.5], [100.1, 100.9, 99.1, 100.4]),
    sym_08 => ([1.0], [2.0, 3.0]),
    sym_09 => ([0.0, 0.0, 0.0], [0.0, 0.0, 0.0]),
    sym_10 => ([1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 11.0, 12.0, 13.0], [14.0, 15.0, 16.0, 17.0, 18.0, 19.0, 20.0, 21.0, 22.0, 23.0, 24.0, 25.0, 26.0]),
    sym_11 => ([0.01, 0.02, 0.03, 0.04], [0.05, 0.06, 0.07, 0.08]),
    sym_12 => ([1000.0, 1001.0, 1002.0], [2000.0, 2001.0, 2002.0]),
    sym_13 => ([-5.0, -4.0, -3.0], [-2.0, -1.0, 0.0]),
    sym_14 => ([1.0, 2.0], [1.0, 2.0]),
    sym_15 => ([1.0, 5.0, 10.0, 50.0, 100.0], [2.0, 6.0, 11.0, 51.0, 101.0]),
    sym_16 => ([1.0, 1.0, 2.0, 2.0, 3.0], [1.0, 2.0, 2.0, 3.0, 3.0]),
    sym_17 => ([1.0, 2.0, 3.0, 4.0, 5.0], [5.0, 4.0, 3.0, 2.0, 1.0]),
    sym_18 => ([10.0, 10.0, 10.0, 10.0, 100.0], [10.0, 10.0, 10.0, 10.0, 10.0]),
    sym_19 => ([1.0, 1.001, 0.999, 1.0, 1.001], [100.0, 100.001, 99.999, 100.0, 100.001]),
    sym_20 => ([0.0, 1.0, 2.0, 3.0], [0.0, 1.0, 2.0, 3.0]),
);

macro_rules! gate_tests {
    ($($name:ident => ($t:expr, $al:expr, $ex:expr, $mi:expr, $si:expr)),* $(,)?) => {
        $(
            #[test]
            fn $name() {
                let gate = GateConfig {
                    threshold_pct: $t,
                    alpha: $al,
                    expect_faster_pct: $ex,
                    baseline_mem_kb: Some(100.0),
                    candidate_mem_kb: Some(120.0),
                    max_mem_increase_pct: $mi,
                    baseline_size_bytes: Some(100),
                    candidate_size_bytes: Some(120),
                    max_size_increase_pct: $si,
                };
                let res = compare_samples(
                    &[10.0, 10.1, 9.9, 10.0, 10.2, 9.8],
                    &[13.0, 13.1, 12.9, 13.0, 13.2, 12.8],
                    &gate,
                );
                assert!(["PASS", "REGRESSION", "IMPROVEMENT", "INCONCLUSIVE", "FAILED_EXPECTATION"].contains(&res.verdict.as_str()));
                assert!(res.delta_pct.is_finite() && res.speedup.is_finite());
                assert!(res.speedup <= SPEEDUP_CAP);
                assert!(res.delta_pct.abs() <= ZERO_BASE_DELTA_CAP);
            }
        )*
    };
}

gate_tests!(
    gate_01 => (1.0, 0.01, None, None, None), gate_02 => (1.0, 0.01, None, Some(10.0), None),
    gate_03 => (1.0, 0.01, None, Some(50.0), Some(10.0)), gate_04 => (1.0, 0.01, Some(10.0), None, None),
    gate_05 => (1.0, 0.05, None, None, None), gate_06 => (1.0, 0.05, None, Some(10.0), Some(10.0)),
    gate_07 => (1.0, 0.05, Some(10.0), Some(10.0), None), gate_08 => (5.0, 0.01, None, None, None),
    gate_09 => (5.0, 0.01, None, Some(10.0), Some(10.0)), gate_10 => (5.0, 0.01, Some(10.0), Some(50.0), Some(10.0)),
    gate_11 => (5.0, 0.05, None, None, None), gate_12 => (5.0, 0.05, None, Some(50.0), None),
    gate_13 => (5.0, 0.05, Some(10.0), None, Some(10.0)), gate_14 => (50.0, 0.01, None, None, None),
    gate_15 => (50.0, 0.01, None, Some(10.0), None), gate_16 => (50.0, 0.01, None, None, Some(10.0)),
    gate_17 => (50.0, 0.05, None, None, None), gate_18 => (50.0, 0.05, None, Some(50.0), Some(10.0)),
    gate_19 => (50.0, 0.05, Some(10.0), Some(10.0), Some(10.0)), gate_20 => (5.0, 0.05, Some(-5.0), None, None),
);

macro_rules! json_valid_tests {
    ($($name:ident => $src:expr),* $(,)?) => {
        $(
            #[test]
            fn $name() {
                assert!(parse_json($src).is_ok(), "expected valid JSON: {}", $src);
            }
        )*
    };
}

macro_rules! json_invalid_tests {
    ($($name:ident => $src:expr),* $(,)?) => {
        $(
            #[test]
            fn $name() {
                assert!(parse_json($src).is_err(), "expected invalid JSON: {}", $src);
            }
        )*
    };
}

json_valid_tests!(
    jv_01 => "null", jv_02 => "true", jv_03 => "false", jv_04 => "0", jv_05 => "-0",
    jv_06 => "12345", jv_07 => "-123.45e-2", jv_08 => "1e+10", jv_09 => "\"hello\"",
    jv_10 => "\"\\\"\\\\\\/\\b\\f\\n\\r\\t\"", jv_11 => "\"\\u0041\"", jv_12 => "\"\\uD83D\\uDE80\"",
    jv_13 => "[]", jv_14 => "[1,2,3]", jv_15 => "{}", jv_16 => "{\"a\":1,\"b\":[true,null,{}]}",
    jv_17 => "  { \"k\" : [ 1.5 , -2.5 ] }  ", jv_18 => "{\"nested\":{\"deep\":{\"x\":42}}}",
    jv_19 => "[null,true,false,\"\"]", jv_20 => "0.0001",
);

json_invalid_tests!(
    ji_01 => "", ji_02 => "   ", ji_03 => "{", ji_04 => "}", ji_05 => "[",
    ji_06 => "]", ji_07 => "{\"a\":}", ji_08 => "{\"a\":1,}", ji_09 => "[1,]",
    ji_10 => "01", ji_11 => ".5", ji_12 => "1.", ji_13 => "1e", ji_14 => "\"unterminated",
    ji_15 => "\"\\x\"", ji_16 => "\"\\u12\"", ji_17 => "\"\\uD800\"", ji_18 => "\"\\uD800\\u0041\"",
    ji_19 => "1 2", ji_20 => "tru", ji_21 => "nul", ji_22 => "fals", ji_23 => "NaN", ji_24 => "Infinity",
    ji_25 => "'\x01'",
);

macro_rules! regex_tests {
    ($($name:ident => ($pat:expr, $txt:expr, $expected:expr)),* $(,)?) => {
        $(
            #[test]
            fn $name() {
                let re = SimpleRegex::compile($pat).unwrap();
                let m = re.search($txt);
                let exp_opt: Option<&str> = $expected;
                match exp_opt {
                    Some(exp) => {
                        let caps = m.expect("expected match");
                        let got = caps.get(1).and_then(|o| o.as_deref()).or_else(|| caps[0].as_deref()).unwrap();
                        assert_eq!(got, exp);
                    }
                    None => assert!(m.is_none()),
                }
            }
        )*
    };
}

regex_tests!(
    rx_01 => ("score=([0-9.]+)", "score=42.5 ms", Some("42.5")),
    rx_02 => ("^val:(\\d+)$", "val:123", Some("123")),
    rx_03 => ("^val:(\\d+)$", "x val:123", None),
    rx_04 => ("(\\d+)ms", "elapsed 99ms", Some("99")),
    rx_05 => ("(?:foo|bar)=(\\w+)", "bar=hello", Some("hello")),
    rx_06 => ("[^0-9]+(\\d+)", "abc456", Some("456")),
    rx_07 => ("a+?(\\d+)", "aaa12", Some("12")),
    rx_08 => ("\\s+(\\d{2,4})", "x  789 y", Some("789")),
    rx_09 => ("x\\t(\\d+)", "x\t77", Some("77")),
    rx_10 => ("(a|b|c)+", "cab", Some("b")),
    rx_11 => ("^line2=(\\d+)", "line1=1\nline2=22", Some("22")),
    rx_12 => ("\\d+", "no digits", None),
    rx_13 => ("\\D+", "12345", None),
    rx_14 => ("\\W+", "abc_123", None),
    rx_15 => ("a{3}", "aa", None),
);

#[test]
fn test_regex_invalid_patterns() {
    for bad in ["[abc", "(abc", "*abc", "+abc", "?abc", "abc\\"] {
        assert!(
            validate_metric_regex(bad).is_err(),
            "should reject: {}",
            bad
        );
    }
}

macro_rules! reporter_adv_tests {
    ($($name:ident => ($lbl:expr, $dlt:expr, $vrd:expr)),* $(,)?) => {
        $(
            #[test]
            fn $name() {
                let svg = render_svg_badge($lbl, $dlt, $vrd);
                assert!(svg.starts_with("<svg") && svg.ends_with("</svg>"));
                assert!(!svg.contains("<script>"));
                let csv = export_csv(&[($lbl, &[1.0, 2.0, f64::NAN])]);
                assert!(csv.starts_with("label,run_index,wall_ms\n"));
                assert!(!csv.contains("\r\n"));
                let sp = sparkline(&[1.0, 2.0, 3.0, { let d: f64 = $dlt; if d.is_finite() { d } else { 0.0 } }]);
                assert_eq!(sp.chars().count(), 4);
                let _ = summarize(&[1.0, 2.0, 3.0, 4.0]);
                let _ = detect_outliers(&[1.0, 2.0, 3.0, 100.0]);
                let _ = detect_bimodality(&[1.0, 1.1, 1.2, 1.3, 50.0, 51.0, 52.0, 53.0]);
                let _ = estimate_complexity(&[(10.0, 1.0), (20.0, 4.0), (40.0, 16.0)]);
                let _ = format_run_markdown;
                let _ = format_compare_markdown;
            }
        )*
    };
}

reporter_adv_tests!(
    rep_01 => ("simple", 0.0, "PASS"),
    rep_02 => ("<script>alert(1)</script>", 12.34, "REGRESSION"),
    rep_03 => ("=CMD()|'/C calc'!A0", -45.6, "IMPROVEMENT"),
    rep_04 => ("+1+1", f64::NAN, "INCONCLUSIVE"),
    rep_05 => ("-2+3", f64::INFINITY, "FAILED_EXPECTATION"),
    rep_06 => ("@SUM(1,2)", 1.0, "UNKNOWN"),
    rep_07 => ("a|b`c\\d&e\"f'g", -1.0, "PASS"),
    rep_08 => ("unicode_🚀_label_exceeding_twenty_eight_characters_long", 5.5, "PASS"),
    rep_09 => ("\tindented", 0.0, "REGRESSION"),
    rep_10 => ("normal_v1.2-rc1", 3.3, "IMPROVEMENT"),
);
