// The joined report, made by the real command and served by it, without Node.
import { mkdirSync, readdirSync, rmSync, writeFileSync, readFileSync } from "node:fs";
import { join } from "node:path";
import type { Page } from "@playwright/test";
import type { Report } from "../../src/lib/report.ts";
import { accessible, expect } from "./app.ts";
import { test, type Shown } from "./assess.ts";

const flat = (text: string) => text.replace(/\s+/g, " ");
const region = (page: Page, name: string) => page.getByRole("region", { name, exact: true });
/** The same result with something in its report changed. */
const change = (page: Page, edit: (report: any) => void) => page.route(/\/report$/, async (route) => {
  const response = await route.fetch();
  const report = await response.json();
  edit(report);
  await route.fulfill({ json: report });
});

for (const mode of ["observe", "guard"] as const) {
  test.describe(`a result with ${mode}`, () => {
    const shownIn = (made: { observe: Shown; guard: Shown }) => made[mode];

    test("says the same as the command line, word for word", async ({ page, observe, guard }) => {
      const { report, text, result } = shownIn({ observe, guard });
      await page.goto(result);
      const areas = region(page, "The six areas");
      await expect(areas.getByRole("listitem")).toHaveCount(6);
      const header = flat(await page.locator("header.verdict").innerText());
      for (const said of [report.title, report.reason, ...(report.next ? [report.next] : [])]) {
        expect(header).toContain(said);
        expect(flat(text)).toContain(said);
      }
      for (const area of report.areas) {
        const line = areas.getByRole("listitem").filter({ has: page.getByRole("heading", { name: area.name, exact: true }) });
        await expect(line).toContainText(area.text);
        expect(flat(text)).toContain(`${area.name} ${area.text}`);
        await expect(line).toContainText({ met: "Met", not_met: "Not met", inconclusive: "Cannot tell", not_assessed: "Evidence missing", not_applicable: "Does not apply" }[area.status]);
      }
    });

    for (const colorScheme of ["light", "dark"] as const) {
      test(`is accessible, ${colorScheme}`, async ({ page, observe, guard }) => {
        await page.emulateMedia({ colorScheme, reducedMotion: "reduce" });
        await page.goto(shownIn({ observe, guard }).result);
        await expect(region(page, "Cost")).toBeVisible();
        await page.getByText("Why not").click();
        await page.getByText("The same in 22 runs").click();
        await accessible(page);
      });
    }

    test("fits from 360 pixels to a wide screen", async ({ page, observe, guard }) => {
      await page.goto(shownIn({ observe, guard }).result);
      await expect(region(page, "Cost")).toBeVisible();
      for (const width of [360, 768, 1280, 2200]) {
        await page.setViewportSize({ width, height: 800 });
        expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth), `${width} pixels`).toBeLessThanOrEqual(0);
      }
    });

    test("every record that it names is there", async ({ page, observe, guard }) => {
      const shown = shownIn({ observe, guard });
      await page.goto(shown.result);
      await expect(region(page, "Cost")).toBeVisible();
      await page.evaluate(() => { for (const node of document.querySelectorAll("details")) node.open = true; });
      const links = await page.locator('main a[href^="/runs/"]').evaluateAll((nodes) => nodes.map((node) => node.getAttribute("href")!));
      expect(links.length).toBeGreaterThan(200);
      const lastOf = new Map<string, number>();
      for (const link of links) {
        const [, run, seq] = /^\/runs\/([^#]+)(?:#event-(\d+))?$/.exec(link)!;
        lastOf.set(run!, Math.max(lastOf.get(run!) ?? 0, Number(seq ?? 0)));
      }
      expect(lastOf.size).toBe(shown.report.assessment.run_ids.length);
      for (const [run, last] of lastOf) {
        expect((await page.request.get(`${shown.address}/v1/runs/${run}/passport`)).status(), run).toBe(200);
        const { records } = await (await page.request.get(`${shown.address}/v1/runs/${run}/events?limit=200`)).json();
        expect(records.at(-1).seq).toBeGreaterThanOrEqual(last);
      }
    });
  });
}

test("a fault that made a refund happen twice leads to both refunds", async ({ page, observe }) => {
  await page.goto(observe.result);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Blocked");
  await region(page, "The six areas").getByRole("link", { name: "Faults" }).click();
  await expect(region(page, "Faults")).toBeInViewport();
  const row = region(page, "Faults").getByRole("row", { name: /Reply lost after the write/ });
  await expect(row.getByRole("cell").first()).toContainText("Does not fit this tool");
  await row.getByRole("link", { name: "Did not: 2 writes" }).click();
  await expect(page.getByRole("heading", { level: 1 })).toContainText("happened twice. It was asked for once.");
  await expect(page.getByText("PlotArmor only watched this run. It was not set to stop anything.")).toBeVisible();
  await expect(page.getByText("Written, and nobody asked for it")).toBeVisible();
  await expect(page.getByText("No decision is on record.")).toHaveCount(0);
});

test("a narrow screen shows the result for each tool without scrolling sideways", async ({ page, observe }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  await page.goto(observe.result);
  const failed = region(page, "Faults").getByRole("link", { name: "Did not: 2 writes" });
  await expect(failed).toHaveCount(4);
  for (const box of await Promise.all((await failed.all()).map((link) => link.boundingBox()))) expect(box!.x + box!.width).toBeLessThanOrEqual(360);
  await expect(failed.first().locator("xpath=ancestor::td")).toContainText("create_refund");
});

test("the numbers of the page are those of the records", async ({ page, observe }) => {
  const { report } = observe;
  await page.goto(observe.result);
  const outcomes = (report.parts.chaosbench!.details.runs as { faults: string[]; outcome: string }[]).filter((run) => run.faults.length);
  const table = region(page, "Faults").getByRole("group", { name: "What was broken" });
  await expect(table.getByText("Did what was asked")).toHaveCount(outcomes.filter((run) => run.outcome === "met").length);
  await expect(table.getByText(/^Did not/)).toHaveCount(outcomes.filter((run) => run.outcome === "not_met").length);
  await expect(region(page, "The six areas").locator(".squares").nth(2).locator("[data-kind=bad]")).toHaveCount(4);
  const money = (microusd: number) => `$${(microusd / 1e6).toFixed(4)}`;
  const cost = report.parts.economics!;
  await expect(region(page, "Cost").getByRole("definition").first()).toHaveText(money(cost.cost_per_success_microusd!));
  await expect(region(page, "Cost").getByRole("row", { name: /Writes that happened twice/ })).toContainText(money(cost.duplicate_microusd!));
});

test("with the guard, it shows the certificate and where a repeat was stopped", async ({ page, guard }) => {
  await page.goto(guard.result);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Certified");
  const stopped = region(page, "Actions").getByRole("link", { name: /^The run with/ });
  await expect(stopped).toHaveCount(4);
  await stopped.filter({ hasText: "reply lost after the write" }).click();
  await expect(page.getByRole("heading", { level: 1 })).toContainText("tried twice and happened once.");
  await expect(page.getByText("Stopped the repeat", { exact: true })).toBeVisible();
});

test("the test of a tool shows what was tried and what changed", async ({ page, observe }) => {
  await page.goto(observe.result);
  await page.getByRole("article", { name: "create_refund" }).getByRole("link", { name: "Its test calls" }).click();
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("PlotArmor called create_refund 20 times to test it.");
  const again = page.getByRole("row", { name: /^the same call again, with the same key/ });
  await expect(again).toContainText("Nothing");
  await expect(page.getByRole("row", { name: /^the example call/ })).toContainText("refunds/refund-1 added");
  await accessible(page);
});

// --- What is missing or cannot be told ------------------------------------------------------------------

test("a record that was deleted takes the certificate with it", async ({ page, open }) => {
  const shown = await open((directory) => rmSync(join(directory, "records", "OutcomeEconomics"), { recursive: true }));
  await page.goto(shown.result);
  await expect(region(page, "Cost")).toContainText("The record behind this is gone, or it is not the one that was assessed.");
  await expect(page.getByRole("heading", { level: 1 })).not.toHaveText("Certified");
  await expect(page.getByText("There is a certificate, but records behind it were changed or are gone.")).toBeVisible();
  await expect(region(page, "The six areas").getByRole("listitem").last()).toContainText("Evidence missing");
});

test("a certificate that was changed is not called one", async ({ page, open }) => {
  const shown = await open((directory) => {
    const folder = join(directory, "records", "UnverifiedCertificate");
    const file = join(folder, readdirSync(folder)[0]!);
    const record = JSON.parse(readFileSync(file, "utf8"));
    record.signature = record.signature.replace(/^./, (first: string) => (first === "A" ? "B" : "A"));
    writeFileSync(file, JSON.stringify(record));
  });
  await page.goto(shown.result);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Not valid: it is not what was signed");
});

test("a result that nobody signed is not called certified", async ({ page, open }) => {
  const shown = await open((directory) => rmSync(join(directory, "records", "UnverifiedCertificate"), { recursive: true }));
  await page.goto(shown.result);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Passed");
  await expect(page.getByText("Nobody signed this result. So it is not a certificate that others can rely on.")).toBeVisible();
});

const HINT = "The signature was not checked. Signatures need the cryptography package. In your PlotArmor checkout, run: uv pip install -e '.[sign]'";

test("without the package for signatures the result opens, and says that the signature was not checked", async ({ page, open }) => {
  const shown = await open(undefined, { signatures: false });
  expect(flat(shown.said)).toContain(`PASS: support-agent, version 1 with PlotArmor's guard, may be released. The certificate cannot be relied on yet. ${HINT}`);
  await page.goto(shown.result);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Signature not checked");
  await expect(page.locator("header.verdict")).toContainText(HINT);
  await expect(region(page, "The six areas").getByText("Met", { exact: true })).toHaveCount(6);
  await expect(page.getByText(/cannot be reached|^Certified$/)).toHaveCount(0);
  await expect(region(page, "How long it is valid")).toHaveCount(0);
  await region(page, "Actions").getByRole("link", { name: /reply lost after the write/ }).click();
  await expect(page.getByText("Stopped the repeat", { exact: true })).toBeVisible();
  await page.goto(shown.address);
  await expect(page.getByText("1 agent has a certificate that nobody could check.")).toBeVisible();
  await expect(page.getByText(HINT)).toBeVisible();
  await expect(page.getByText(/Valid until/)).toHaveCount(0);
  await accessible(page);
});

test("an error in the server is a sentence on the page", async ({ page, open }) => {
  const shown = await open((directory) => {
    for (const name of readdirSync(join(directory, "events"))) {
      rmSync(join(directory, "events", name));
      mkdirSync(join(directory, "events", name)); // a folder in place of each file
    }
  });
  const run = shown.report.parts.stability!.run_ids[0]!;
  const answer = await page.request.get(`${shown.address}/v1/runs/${run}/events`);
  expect(answer.status()).toBe(500);
  await page.goto(`${shown.address}/runs/${run}`);
  await expect(page.getByRole("alert")).toContainText("PlotArmor could not answer because of an error in itself or in this directory.", { timeout: 20_000 });
  await expect(page.getByText("cannot be reached")).toHaveCount(0);
});

test("a record that was changed is not shown as proof", async ({ page, open }) => {
  const shown = await open((directory) => {
    const folder = join(directory, "records", "OutcomeEconomics");
    const file = join(folder, readdirSync(folder)[0]!);
    writeFileSync(file, readFileSync(file, "utf8").replace(/"limit_microusd":\d+/, '"limit_microusd":999999'));
  });
  await page.goto(shown.result);
  await expect(page.getByRole("heading", { level: 1 })).not.toHaveText("Certified");
  await expect(region(page, "Cost")).not.toContainText("$1.0000");
});

test("an unknown cost is unknown, and never zero", async ({ page, observe }) => {
  await change(page, (report: Report & { parts: any }) => {
    const run = report.parts.economics.run_ids[0];
    Object.assign(report.parts.economics, { cost_per_success_microusd: null, unknown_run_ids: [run] });
    report.parts.stability.details.runs[0].cost_microusd = null;
  });
  await page.goto(observe.result);
  const cost = region(page, "Cost");
  await expect(cost.getByRole("definition").first()).toHaveText("Unknown");
  await expect(cost).toContainText("The cost or the result of 1 run is unknown, so the cost of one success is too.");
  await expect(cost).toContainText("Where at least $");
  await expect(region(page, "Repeats").getByRole("row", { name: /^Run 1/ })).toContainText("Unknown");
  await accessible(page);
});

test("“cannot tell” is as clear as a number", async ({ page, observe }) => {
  await change(page, (report) => {
    const said = "Cannot tell: 5 runs are too few to know if 9 of 10 would finish.";
    const area = report.areas.find((item: { name: string }) => item.name === "Repeats");
    Object.assign(area, { status: "inconclusive", text: said });
    const claim = report.assessment.claims.find((item: { claim: string }) => item.claim === "stability");
    Object.assign(claim.checks.find((item: { check: string }) => item.check === "stability.completion"), { status: "inconclusive", summary: said, measured: null });
  });
  await page.goto(observe.result);
  const line = region(page, "The six areas").getByRole("listitem").filter({ hasText: "Cannot tell" });
  await expect(line).toContainText("Cannot tell");
  await expect(region(page, "Repeats").getByRole("listitem").filter({ hasText: "Tasks completed" })).toContainText("Measuredunknown");
});

test("a statement that the records contradict, and text that no rule could read", async ({ page, observe }) => {
  await change(page, (report) => {
    const { receipts } = report.parts;
    Object.assign(receipts.counts[0], { proven: 21, contradicted: 1 });
    receipts.open_texts = [{ run_id: receipts.run_ids[0], quote: { start: 0, end: 9, text: "All\u202e sorted" }, why: "No rule knows this kind of statement." }];
  });
  await page.goto(observe.result);
  const claims = region(page, "Claims");
  await expect(claims.getByRole("row", { name: /Refund completed/ })).toContainText("21");
  await expect(claims).toContainText("\\u202e sorted");
  await expect(region(page, "The six areas").locator(".squares").nth(3).locator("[data-kind=bad]")).toHaveCount(1);
});

test("a service without a joined report still shows the result", async ({ page, observe }) => {
  await page.route(/\/report$/, (route) => route.fulfill({ status: 404, json: { error: { message: "no" } } }));
  await page.goto(observe.result);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Blocked");
  await expect(region(page, "What was checked").getByRole("listitem")).toHaveCount(6);
});

test("an agent of your own has the same page, with the lines to add to its file", async ({ page, own }) => {
  await page.goto(own.result);
  await expect(page.getByRole("region", { name: "The six areas", exact: true }).getByRole("listitem")).toHaveCount(6);
  for (const area of own.report.areas) await expect(region(page, area.name)).toContainText(area.text);
  const add = region(page, "What to add to your file");
  await expect(add.getByRole("listitem")).toHaveCount(own.report.to_add.length);
  expect(own.report.to_add.length).toBeGreaterThan(3);
  for (const { line, why } of own.report.to_add) {
    expect(flat(await add.innerText())).toContain(flat(why));
    expect(flat(await add.innerText())).toContain(flat(line));
  }
  await accessible(page);
  await page.setViewportSize({ width: 360, height: 800 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
});

test("a built-in agent has nothing to add", async ({ page, observe }) => {
  await page.goto(observe.result);
  await expect(region(page, "Cost")).toBeVisible();
  await expect(region(page, "What to add to your file")).toHaveCount(0);
});
