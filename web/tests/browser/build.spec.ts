import { readdirSync, readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";

// These tests run on the production build, because `npm run test:browser` has just made it.
const files = readdirSync("dist", { recursive: true, encoding: "utf8" }).filter((name) => /\.(html|js|css)$/.test(name));

test("the build holds nothing of the mock", () => {
  expect(files.length).toBeGreaterThan(2);
  for (const name of files) expect(readFileSync(`dist/${name}`, "utf8"), name).not.toMatch(/org-synthetic|support-desk|scripted-1|run-ticket|example-api|synthetic-key/);
});

test("the build loads nothing from another place, and nothing inline", () => {
  const html = readFileSync("dist/index.html", "utf8");
  expect(html).not.toMatch(/<script(?![^>]*\bsrc=)|<style|\son\w+=|https?:/);
  for (const name of files.filter((file) => file.endsWith(".css"))) expect(readFileSync(`dist/${name}`, "utf8")).not.toMatch(/url\((?!["']?\/assets\/)/);
});
