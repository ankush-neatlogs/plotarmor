import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";

/** The Python with PlotArmor: `uv sync` in the repository makes it. Without it, the tests fail. */
export const python = process.env.PLOTARMOR_PYTHON ?? fileURLToPath(new URL("../../../.venv/bin/python", import.meta.url));

if (!existsSync(python)) throw new Error(`there is no ${python}. Run "uv sync" in the repository, or set PLOTARMOR_PYTHON`);

/** Run a script of tests/python/ with this input, and return what it printed. */
export function ask<T>(script: string, args: readonly string[], input: unknown): T {
  const path = fileURLToPath(new URL(`python/${script}`, import.meta.url));
  const done = spawnSync(python, ["-W", "error", path, ...args], { input: JSON.stringify(input), encoding: "utf8", maxBuffer: 2 ** 28 });
  if (done.status !== 0) throw new Error(done.stderr || String(done.error));
  return JSON.parse(done.stdout);
}
