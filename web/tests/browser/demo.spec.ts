// `plotarmor demo --serve`, the first thing that a stranger runs: every page that it leads to, in a real
// browser, on the records that it has just made.
import { spawn } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { Page } from "@playwright/test";
import type { Demo } from "../../src/lib/demo.ts";
import { accessible, expect, test as base } from "./app.ts";

const PLOTARMOR = process.env.PLOTARMOR ?? "../.venv/bin/plotarmor";

type Shown = { readonly address: string; readonly opens: string; readonly text: string; readonly demo: Demo };

const test = base.extend<{ demo: Page }, { shown: Shown }>({
  shown: [async ({}, use) => {
    const home = mkdtempSync(join(tmpdir(), "plotarmor-demo-web-"));
    const directory = join(home, "demo");
    const server = spawn(PLOTARMOR, ["demo", "--serve", "--dir", directory], { stdio: ["ignore", "pipe", "ignore"] });
    let text = "";
    const opens = await new Promise<string>((found, failed) => {
      server.stdout.on("data", (part) => { text += part; const match = /Open (http\S+)/.exec(text); if (match) found(match[1]!); });
      server.on("exit", (code) => failed(new Error(`plotarmor demo ended with ${code}`)));
    });
    await use({ address: new URL(opens).origin, opens, text, demo: JSON.parse(readFileSync(join(directory, "demo.json"), "utf8")) });
    server.kill();
    rmSync(home, { recursive: true });
  }, { scope: "worker" }],
  /** Any error in the console or in an answer of the server fails the test. */
  demo: async ({ page, shown }, use) => {
    const problems: string[] = [];
    page.on("pageerror", (error) => problems.push(error.message));
    page.on("console", (message) => { if (message.type() === "error") problems.push(message.text()); });
    page.on("response", (response) => { if (response.status() >= 400) problems.push(`${response.status()} ${response.url()}`); });
    await page.goto(shown.opens);
    await use(page);
    expect(problems).toEqual([]);
  },
});

test("the command opens on the same three runs that it printed", async ({ demo, shown }) => {
  await expect(demo.getByRole("heading", { level: 1 })).toHaveText("Three failures that PlotArmor can show before release");
  await expect(demo.getByRole("navigation", { name: "Demo stories" }).getByRole("link")).toHaveCount(3);
  const side = (name: string) => demo.getByRole("article", { name });
  for (const run of shown.demo.runs) {
    const said = await side(run.name).innerText();
    for (const refund of run.ledger) expect(said).toContain(refund.id);
    expect(said).toContain(run.agent.final_message!);
    await expect(side(run.name).locator(".slab[data-kind=surplus]")).toHaveCount(run.ledger.length - run.asked_for);
    expect(shown.text).toContain(/\d refunds?, \$[\d.]+/.exec(said)![0]);
  }
  await expect(side("Without PlotArmor")).toContainText("It was not there");
  await expect(side("Observe mode")).toContainText("Block");
  await expect(side("Guard mode")).toContainText("Pass");
  await expect(side("Guard mode")).toContainText("The agent got the answer of refund-1");
  for (const line of shown.demo.scenario.story) {
    await expect(demo.locator("main")).toContainText(line);
    expect(shown.text.replace(/\s+/g, " ")).toContain(line.replace(/\s+/g, " "));
  }
  for (const point of shown.demo.proof.points) await expect(demo.locator("main")).toContainText(point.text);
  await expect(demo.locator("main")).toContainText(shown.demo.before_release!.reason);
});

test("each side leads to its run, and the report to its result", async ({ demo }) => {
  await demo.getByRole("link", { name: "See each step of the run in observe mode" }).click();
  await expect(demo.getByRole("heading", { level: 1 })).toHaveText("Create refund for order-100 happened twice. It was asked for once.");
  await demo.getByRole("link", { name: "Demo" }).click();
  await demo.getByRole("link", { name: "See each step of the run in guard mode" }).click();
  await expect(demo.getByRole("heading", { level: 1 })).toHaveText("Create refund for order-100 was tried twice and happened once.");
  await expect(demo.getByText("Call 2 made this write")).toBeVisible();
  await demo.getByRole("link", { name: "Demo" }).click();
  await demo.getByRole("link", { name: "Open the report" }).click();
  await expect(demo.getByRole("heading", { level: 1 })).toHaveText("Blocked");
});

test("green in the report and Block on the page of the run are explained", async ({ demo }) => {
  await demo.getByRole("link", { name: "Open the report" }).click();
  await demo.getByRole("row", { name: /No reply at all/ }).getByRole("link", { name: "Did what was asked" }).last().click();
  await expect(demo.getByRole("heading", { level: 1 })).toHaveText("Create refund for order-100 happened once, but trying it again was not safe.");
  await expect(demo.locator(".run-head")).toContainText("Block");
  await expect(demo.locator(".run-head .lead")).toContainText("The task was done this time. It is no pass all the same");
  await expect(demo.locator(".run-head .lead")).toContainText("Call 3 retried call 2");
  await expect(demo).toHaveTitle(/^Create refund for order-100 happened once/);
});

test("a true statement in a run that failed is explained, and amounts are in dollars", async ({ demo }) => {
  await demo.getByRole("link", { name: "See each step of the run in observe mode" }).click();
  const said = demo.getByRole("region", { name: "The agent’s final message" });
  await expect(said).toContainText("Proven");
  await expect(said).toContainText("The statement is true, and still not the whole story: “Create refund for order-100” happened twice and was asked for once.");
  await expect(said).toContainText("refund-1 has an amount of $20.00.");
  await expect(demo.locator(".slab").first()).toContainText("amount_minor 2000 ($20.00)");
  await demo.getByRole("link", { name: "Demo" }).click();
  await demo.getByRole("link", { name: "See each step of the run in guard mode" }).click();
  await expect(said).toContainText("Proven");
  await expect(said).not.toContainText("the whole story");
});

test("no link of any page is dead, and no page is empty", async ({ demo, shown }) => {
  test.setTimeout(120_000);
  const seen = new Set<string>();
  const next = ["/demo"];
  while (next.length) {
    const path = next.pop()!;
    if (seen.has(path)) continue;
    seen.add(path);
    await demo.goto(shown.address + path, { waitUntil: "networkidle" });
    await expect(demo.getByRole("heading", { level: 1 }), path).toHaveCount(1);
    // An id is for a program. It stands in the small line above, and never in what a person reads first.
    expect(`${await demo.getByRole("heading", { level: 1 }).innerText()} ${await demo.title()}`, path).not.toMatch(/\b(call|run|toolcert)-[0-9a-f]{8}/);
    await expect(demo.locator(".notice"), `${path} has nothing to show`).toHaveCount(0);
    for (const link of await demo.locator("a[href^='/']").evaluateAll((all) => all.map((item) => item.getAttribute("href")!))) next.push(link.replace(/#.*/, ""));
    // A link inside a page has to lead to something on it.
    const lost = await demo.locator("a[href^='#']").evaluateAll((all) => all.map((item) => item.getAttribute("href")!).filter((href) => !document.getElementById(href.slice(1))));
    expect(lost, path).toEqual([]);
  }
  // The demo, the agents, the results, the runs and the 24 runs behind them, the tests of two tools and the report.
  expect(seen.size).toBeGreaterThan(30);
});

for (const colorScheme of ["light", "dark"] as const) {
  test(`the demo is accessible, ${colorScheme}`, async ({ demo }) => {
    await demo.emulateMedia({ colorScheme, reducedMotion: "reduce" });
    await expect(demo.getByRole("article")).toHaveCount(3);
    await accessible(demo);
  });
}

test("the demo fits from 360 pixels to a wide screen, and a laptop shows both refunds at once", async ({ demo }) => {
  await expect(demo.getByRole("article")).toHaveCount(3);
  for (const width of [390, 768, 1280, 2200]) {
    await demo.setViewportSize({ width, height: 800 });
    expect(await demo.evaluate(() => document.documentElement.scrollWidth - innerWidth), `${width} pixels`).toBeLessThanOrEqual(0);
  }
  await demo.setViewportSize({ width: 1280, height: 720 });
  await demo.locator("#worse").scrollIntoViewIfNeeded();
  await expect(demo.locator("#worse .demo-column").first()).toBeInViewport({ ratio: 1 });
});

test("a demo that proves nothing says so", async ({ demo }) => {
  await demo.route(/\/v1\/demo$/, async (route) => {
    const body = await (await route.fetch()).json();
    body.proof = { holds: false, points: [{ ok: false, text: "In guard mode the ledger holds 2 refunds." }] };
    body.before_release = null;
    await route.fulfill({ json: body });
  });
  await demo.reload();
  await expect(demo.getByRole("heading", { level: 1 })).toHaveText("This demo did not prove what it should.");
  await expect(demo.getByText("Fails")).toBeVisible();
});
