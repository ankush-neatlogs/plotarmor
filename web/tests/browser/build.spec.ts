import { execFileSync } from "node:child_process";
import { readdirSync, readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";

const BUILD = "../src/plotarmor/webapp";
// These tests run on the production build, because `npm run test:browser` has just made it.
const files = readdirSync(BUILD, { recursive: true, encoding: "utf8" }).filter((name) => /\.(html|js|css)$/.test(name));

test("the build holds nothing of the mock", () => {
  expect(files.length).toBeGreaterThan(2);
  for (const name of files) expect(readFileSync(`${BUILD}/${name}`, "utf8"), name).not.toMatch(/org-synthetic|support-desk|scripted-1|run-ticket|example-api|synthetic-key/);
});

test("the words for the checks are those of the command line", () => {
  const python = (process.env.PLOTARMOR ?? "../.venv/bin/plotarmor").replace(/plotarmor$/, "python");
  execFileSync(python, ["scripts/words.py", "--check"], { stdio: "inherit" });
});

test("the build loads nothing from another place, and nothing inline", () => {
  const html = readFileSync(`${BUILD}/index.html`, "utf8");
  expect(html).not.toMatch(/<script(?![^>]*\bsrc=)|<style|\son\w+=|https?:/);
  for (const name of files.filter((file) => file.endsWith(".css"))) expect(readFileSync(`${BUILD}/${name}`, "utf8")).not.toMatch(/url\((?!["']?\/assets\/)/);
});
