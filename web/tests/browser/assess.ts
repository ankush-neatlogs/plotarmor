import { execFileSync, spawn } from "node:child_process";
import { cpSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { Report } from "../../src/lib/report.ts";
import { test as base } from "./app.ts";

const PLOTARMOR = process.env.PLOTARMOR ?? "../.venv/bin/plotarmor";

export type Assessed = { readonly directory: string; readonly report: Report; readonly text: string };
export type Shown = Assessed & { readonly address: string; readonly result: string; readonly said: string };

const readAll = (directory: string): Assessed => ({
  directory, report: JSON.parse(readFileSync(join(directory, "report.json"), "utf8")), text: readFileSync(join(directory, "report.txt"), "utf8"),
});

/** `plotarmor assess`, once with the guard and once without. Exit code 1 means BLOCK, which is a result. */
function assess(home: string, guard: boolean): Assessed {
  const directory = join(home, guard ? "guard" : "observe");
  const args = ["assess", "--dir", directory, "--key", join(home, "key"), ...(guard ? ["--guard"] : [])];
  try {
    execFileSync(PLOTARMOR, args, { stdio: "ignore" });
  } catch (error) {
    if ((error as { status?: number }).status !== 1) throw error;
  }
  return readAll(directory);
}

/** An agent with tools of its own, from its file. */
function assessOwn(home: string): Assessed {
  const directory = join(home, "own");
  try {
    execFileSync(PLOTARMOR, ["assess", "../examples/own_agent/studio.py", "--dir", directory], { stdio: "ignore" });
  } catch (error) {
    if ((error as { status?: number }).status !== 1) throw error;
  }
  return readAll(directory);
}

/** `plotarmor show` on a free port. The caller stops it. */
async function show(assessed: Assessed, env: Record<string, string> = {}) {
  const server = spawn(PLOTARMOR, ["show", assessed.directory], { stdio: ["ignore", "pipe", "inherit"], env: { ...process.env, PYTHONUNBUFFERED: "1", ...env } });
  let said = "";
  const address = await new Promise<string>((found, failed) => {
    server.stdout.on("data", (line) => { said += line; const match = /http:\/\/[^/\s]+/.exec(String(line)); if (match) found(match[0]); });
    server.on("exit", (code) => failed(new Error(`plotarmor show ended with ${code}`)));
  });
  const shown: Shown = { ...assessed, address, said, result: `${address}/results/${assessed.report.assessment.assessment_id}` };
  return { shown, stop: () => server.kill() };
}

type Made = { home: string; observe: Assessed; guard: Assessed; own: Assessed };

export const test = base.extend<{ open: (change?: (directory: string) => void, options?: { signatures: boolean }) => Promise<Shown> }, { made: Made; observe: Shown; guard: Shown; own: Shown }>({
  made: [async ({}, use) => {
    const home = mkdtempSync(join(tmpdir(), "plotarmor-web-"));
    await use({ home, observe: assess(home, false), guard: assess(home, true), own: assessOwn(home) });
    rmSync(home, { recursive: true });
  }, { scope: "worker" }],
  observe: [async ({ made }, use) => { const { shown, stop } = await show(made.observe); await use(shown); stop(); }, { scope: "worker" }],
  guard: [async ({ made }, use) => { const { shown, stop } = await show(made.guard); await use(shown); stop(); }, { scope: "worker" }],
  own: [async ({ made }, use) => { const { shown, stop } = await show(made.own); await use(shown); stop(); }, { scope: "worker" }],
  /** The guarded result in a copy that the test may change. Without `signatures` it is served by a Python
   * that has no package for them, like a plain install. */
  open: async ({ made }, use) => {
    const stops: (() => void)[] = [];
    await use(async (change, { signatures } = { signatures: true }) => {
      const directory = mkdtempSync(join(made.home, "copy-"));
      cpSync(made.guard.directory, directory, { recursive: true });
      change?.(directory);
      const blocked = join(made.home, "blocked");
      mkdirSync(join(blocked, "cryptography"), { recursive: true });
      writeFileSync(join(blocked, "cryptography", "__init__.py"), 'raise ImportError("not installed")\n');
      const { shown, stop } = await show({ ...made.guard, directory }, signatures ? {} : { PYTHONPATH: blocked });
      stops.push(stop);
      return shown;
    });
    for (const stop of stops) stop();
  },
});
