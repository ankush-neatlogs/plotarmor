// The page works as it is written: build, install, run the program, check it, and see that output.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, test } from "node:test";

import { python } from "./python.ts";

const root = join(import.meta.dirname, "..");
const page = readFileSync(join(root, "README.md"), "utf8");
const folder = mkdtempSync(join(tmpdir(), "plotarmor-ts-"));
after(() => rmSync(folder, { recursive: true, force: true }));

const block = (kind: string) => page.match(new RegExp(`\`\`\`${kind}\n(.*?)\`\`\``, "s"))?.[1] ?? assert.fail(kind);

test("the first run of the README, with the built package", () => {
  const compiler = join(root, "node_modules/typescript/bin/tsc");
  execFileSync(process.execPath, [compiler, "-p", join(root, "tsconfig.build.json")]);
  mkdirSync(join(folder, "node_modules/@plotarmor"), { recursive: true });
  symlinkSync(root, join(folder, "node_modules/@plotarmor/client"));
  writeFileSync(join(folder, "agent.mts"), block("ts"));
  symlinkSync(join(root, "node_modules/@types"), join(folder, "node_modules/@types"));
  writeFileSync(join(folder, "tsconfig.json"), JSON.stringify({
    compilerOptions: { strict: true, noEmit: true, module: "NodeNext", target: "ES2023", types: ["node"] }, include: ["agent.mts"],
  }));
  execFileSync(process.execPath, [compiler, "-p", folder], { stdio: "pipe" }); // as a user would have it, with every strict rule
  writeFileSync(join(folder, "check.py"), block("python"));
  const said = execFileSync(process.execPath, ["--disable-warning=ExperimentalWarning", "agent.mts"], { cwd: folder, encoding: "utf8" });
  assert.equal(said, "");
  assert.equal(execFileSync(python, ["check.py"], { cwd: folder, encoding: "utf8" }), block("text"));
  // What the tools sent and received is for nobody else, and must not be committed by accident.
  assert.equal(readFileSync(join(folder, ".plotarmor/.gitignore"), "utf8"), "*\n");
  assert.equal(statSync(join(folder, ".plotarmor/events")).mode & 0o077, 0);
});

test("every link goes somewhere", () => {
  for (const [, target] of page.matchAll(/\]\((?!https?:)([^)#]+)(?:#[^)]*)?\)/g)) {
    assert.ok(existsSync(join(root, target!)), target);
  }
});
