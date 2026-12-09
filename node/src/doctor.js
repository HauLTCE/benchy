import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { getEnvironmentInfo } from "./runner.js";

function collectGovernors() {
  const cpuRoot = "/sys/devices/system/cpu";
  if (!fs.existsSync(cpuRoot)) return [];
  const govs = [];
  try {
    for (const entry of fs.readdirSync(cpuRoot)) {
      if (!/^cpu\d+$/.test(entry)) continue;
      const govPath = path.join(cpuRoot, entry, "cpufreq", "scaling_governor");
      try {
        const text = fs.readFileSync(govPath, "utf8").trim();
        if (text) govs.push(text);
      } catch {
        // ignore missing/unreadable cpu governor
      }
    }
  } catch {
    // ignore
  }
  return govs;
}

export function runDoctor() {
  const checks = [];
  const envInfo = getEnvironmentInfo();
  const cpuCount = envInfo.cpu_count;

  const load = os.loadavg();
  if (load && load.length >= 1 && os.platform() !== "win32") {
    const ratio = load[0] / Math.max(cpuCount, 1);
    const status = ratio < 0.7 ? "ok" : ratio < 1.2 ? "warn" : "fail";
    checks.push({
      name: "cpu_load",
      status,
      value: `${load[0].toFixed(2)} / ${cpuCount} cores (ratio ${ratio.toFixed(2)})`,
      advice: status === "ok" ? "" : "Close heavy background processes for lower variance.",
    });
  }

  const govs = collectGovernors();
  if (govs.length) {
    const uniqueGovs = [...new Set(govs)].sort();
    const allPerf = uniqueGovs.every((g) => g === "performance");
    checks.push({
      name: "cpu_governor",
      status: allPerf ? "ok" : "warn",
      value: uniqueGovs.join(", "),
      advice: allPerf ? "" : "Switch all CPUs to 'performance' governor if possible.",
    });
  }

  const debugFlags = [];
  if (process.env.PYTHONDEBUG) debugFlags.push("PYTHONDEBUG");
  if (process.env.PYTHONDEVMODE) debugFlags.push("PYTHONDEVMODE");
  if (process.env.NODE_ENV === "development") debugFlags.push("NODE_ENV=development");
  if (process.env.NODE_OPTIONS) debugFlags.push("NODE_OPTIONS");
  if (process.env.DEBUG) debugFlags.push("DEBUG");
  if (process.env.RUST_LOG) debugFlags.push("RUST_LOG");
  checks.push({
    name: "debug_env",
    status: debugFlags.length ? "warn" : "ok",
    value: debugFlags.length ? debugFlags.join(", ") : "clean",
    advice: debugFlags.length ? "Unset debug env vars to avoid extra logging overhead." : "",
  });

  checks.push({
    name: "cpu_cores",
    status: cpuCount >= 2 ? "ok" : "warn",
    value: String(cpuCount),
    advice: cpuCount >= 2 ? "" : "Single-core runner: increase --runs for tighter intervals.",
  });

  const warnings = checks.filter((c) => c.status === "warn").length;
  const failures = checks.filter((c) => c.status === "fail").length;
  const readiness = failures === 0 && warnings === 0 ? "READY" : failures === 0 ? "NOISY" : "UNSTABLE";
  return {
    mode: "doctor",
    readiness,
    os: envInfo.os,
    arch: envInfo.arch,
    cpu_count: cpuCount,
    checks,
  };
}
