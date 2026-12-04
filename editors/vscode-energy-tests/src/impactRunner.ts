import { execFile } from "child_process";
import {
  CalibrateReport,
  ImpactCompareReport,
  ImpactRecord,
  ImpactStatusReport,
  parseCalibrateReport,
  parseCompareReport,
  parseImpactRecord,
  parseStatusReport,
} from "./impactModel";
import { RunnerProcessError } from "./runner";

export interface ImpactRunnerConfig {
  pythonPath: string;
  rootDir: string;
  socketPath: string;
  modelPath: string;
  preSeconds: number;
  postSeconds: number;
  quickCalibrate: boolean;
}

function execImpact(
  config: ImpactRunnerConfig,
  subArgs: string[],
  timeoutMs = 600_000
): Promise<{ stdout: string; stderr: string }> {
  const prefix = ["-m", "pywattch.impact.cli"];
  if (config.socketPath) {
    prefix.push("--socket", config.socketPath);
  }
  const args = [...prefix, ...subArgs];
  return new Promise((resolve, reject) => {
    execFile(
      config.pythonPath,
      args,
      { cwd: config.rootDir, maxBuffer: 64 * 1024 * 1024, timeout: timeoutMs },
      (error, stdout, stderr) => {
        if (error && !stdout) {
          reject(
            new RunnerProcessError(
              `wattch-impact failed: ${error.message}. ` +
                `Is pywattch >= 0.4.0 installed for '${config.pythonPath}'?`,
              stderr
            )
          );
          return;
        }
        resolve({ stdout, stderr });
      }
    );
  });
}

export async function checkImpactStatus(
  config: ImpactRunnerConfig
): Promise<ImpactStatusReport> {
  const args = ["status", "--format", "json"];
  if (config.modelPath) {
    args.push("--model", config.modelPath);
  }
  const { stdout } = await execImpact(config, args, 15_000);
  return parseStatusReport(stdout);
}

export async function calibrateImpactHost(
  config: ImpactRunnerConfig
): Promise<CalibrateReport> {
  const args = ["calibrate", "--format", "json", "--quiet"];
  if (config.modelPath) {
    args.push("--model", config.modelPath);
  }
  if (config.quickCalibrate) {
    args.push("--quick");
  }
  const { stdout } = await execImpact(config, args, 180_000);
  return parseCalibrateReport(stdout);
}

export async function measureCommandImpact(
  config: ImpactRunnerConfig,
  shellCommand: string
): Promise<ImpactRecord> {
  const args = [
    "run",
    "--format",
    "json",
    "--pre-s",
    String(config.preSeconds),
    "--post-s",
    String(config.postSeconds),
    "--quiet-target",
  ];
  if (config.modelPath) {
    args.push("--model", config.modelPath);
  }
  args.push("--", "/bin/sh", "-c", shellCommand);
  const { stdout } = await execImpact(config, args);
  return parseImpactRecord(stdout);
}

export async function compareCommandImpacts(
  config: ImpactRunnerConfig,
  cmdA: string,
  cmdB: string,
  repeats = 1
): Promise<ImpactCompareReport> {
  const args = [
    "compare",
    "--format",
    "json",
    "--shell",
    "--repeats",
    String(repeats),
    "--pre-s",
    String(config.preSeconds),
    "--post-s",
    String(config.postSeconds),
    "--quiet-target",
    "--cmd-a",
    cmdA,
    "--cmd-b",
    cmdB,
  ];
  if (config.modelPath) {
    args.push("--model", config.modelPath);
  }
  const { stdout } = await execImpact(config, args);
  return parseCompareReport(stdout);
}
