/** Spawn the real Rust wattch-testd for integration tests. */

import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { existsSync, rmSync } from "node:fs";
import net from "node:net";
import path from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import { fileURLToPath } from "node:url";

// Compiled location: <package>/build-test/test/helpers/testd.js
const here = path.dirname(fileURLToPath(import.meta.url));
export const PACKAGE_ROOT = path.resolve(here, "../../..");
export const REPO_ROOT = path.resolve(PACKAGE_ROOT, "../..");
export const TESTD =
  process.env.WATTCH_TESTD ?? path.join(REPO_ROOT, "target", "debug", "wattch-testd");
export const SCENARIO = path.join(REPO_ROOT, "examples", "scenarios", "laptop_cpu_gpu_nested.json");

/** `skip` option for node:test: a reason string when the binary is missing. */
export const TESTD_SKIP: string | false = existsSync(TESTD)
  ? false
  : "build wattch-testd first: cargo build -p wattch-testd";

export interface Testd {
  readonly socketPath: string;
  stop(): Promise<void>;
}

export async function startTestd(): Promise<Testd> {
  const socketPath = `/tmp/wattch-testd-jstest-${process.pid}-${randomUUID().slice(0, 8)}.sock`;
  const child = spawn(TESTD, ["--scenario", SCENARIO, "--socket", socketPath], {
    stdio: "ignore",
  });
  let spawnError: Error | null = null;
  const exited = new Promise<void>((resolve) => {
    child.once("exit", () => resolve());
    child.once("error", (error) => {
      spawnError = error;
      resolve();
    });
  });
  const stop = async (): Promise<void> => {
    if (child.exitCode === null && child.signalCode === null && spawnError === null) {
      child.kill("SIGTERM");
    }
    await exited;
    rmSync(socketPath, { force: true });
  };
  // The socket file appears at bind(), slightly before listen(): wait until a
  // probe connection is accepted, not merely for the file.
  const deadline = Date.now() + 5000;
  while (!existsSync(socketPath) || !(await accepts(socketPath))) {
    if (spawnError !== null || child.exitCode !== null || Date.now() > deadline) {
      await stop();
      throw new Error(`wattch-testd did not listen on ${socketPath}`);
    }
    await sleep(20);
  }
  return { socketPath, stop };
}

/** Resolves once the probe's handle is released, so it never outlives the check. */
function accepts(socketPath: string): Promise<boolean> {
  return new Promise((resolve) => {
    let connected = false;
    const probe = net.createConnection({ path: socketPath });
    probe.once("connect", () => {
      connected = true;
      probe.destroy();
    });
    probe.once("error", () => probe.destroy());
    probe.once("close", () => resolve(connected));
  });
}
