import { accessible, expect, test } from "./app.ts";

const PAGES: Record<string, string> = {
  agents: "/",
  results: "/results",
  certificate: "/certificates/certificate-refund-1.4.0",
  "a baseline": "/certificates/baseline-invoice-0.9.2",
  "a certificate that was taken back": "/certificates/certificate-outreach-3.0.1",
  "a blocked result": "/results/assessment-refund-1.5.0",
  "a production result": "/results/window-booking-2.1.0-w52",
  "one claim": "/results/assessment-refund-1.4.0/toolcert",
  runs: "/runs",
  "a stopped duplicate": "/runs/run-build-1.4.0-lost-reply",
  "a duplicate that happened": "/runs/run-build-1.5.0-lost-reply",
  "three attempts": "/runs/run-welcome-77",
  "a crash": "/runs/run-invoice-c-204-nov",
  "missing evidence": "/runs/run-renewal-318",
  "an open run": "/runs/run-ticket-2119",
  "a sub-agent": "/runs/run-trip-5530-notify",
  "hostile text": "/runs/run-offboard-19",
  "no such page": "/nothing/here",
};

for (const [name, path] of Object.entries(PAGES)) {
  test.describe(name, () => {
    for (const colorScheme of ["light", "dark"] as const) {
      test(`is accessible, ${colorScheme}`, async ({ app }) => {
        await app.emulateMedia({ colorScheme, reducedMotion: "reduce" });
        await app.goto(path);
        await expect(app.locator("main h1, main h2").first()).toBeVisible();
        await app.waitForLoadState("networkidle");
        await accessible(app);
      });
    }

    test("fits from 360 pixels to a wide screen", async ({ app }) => {
      await app.goto(path);
      await app.waitForLoadState("networkidle");
      for (const width of [360, 768, 960, 1280, 2200]) {
        await app.setViewportSize({ width, height: 800 });
        expect(await app.evaluate(() => document.documentElement.scrollWidth - innerWidth), `${width} pixels`).toBeLessThanOrEqual(0);
      }
    });
  });
}

test("the agents page says what needs a look, and leads to the reason", async ({ app }) => {
  await app.goto("/");
  await expect(app.getByText("1 agent needs a look in production, 1 lost its certificate")).toBeVisible();
  const refund = app.getByRole("listitem").filter({ has: app.getByRole("heading", { name: "refund-agent" }) });
  await expect(refund).toContainText("Version 1.5.0 Blocked");
  await expect(refund).toContainText("Version 1.4.0 Certified");
  await refund.getByRole("link", { name: "Version 1.5.0 Blocked" }).click();
  await expect(app.getByRole("heading", { level: 1 })).toHaveText("Blocked");
  await expect(app).toHaveTitle("Blocked: refund-agent 1.5.0 · PlotArmor");
  // From the verdict to the exact record behind it.
  await app.getByRole("link", { name: "Event 15 of run-build-1.5.0-lost-reply" }).first().click();
  await expect(app.locator("#event-15")).toHaveAttribute("open", "");
  await expect(app.locator("#event-15")).toContainText('"refund-2"');
  await expect(app.locator("#event-15 summary")).toBeFocused();
});

test("a warning never looks certified", async ({ app }) => {
  await app.goto("/certificates/baseline-invoice-0.9.2");
  await expect(app.getByRole("heading", { level: 1 })).toHaveText("Not certified");
  await expect(app.getByText("It is not a certificate.")).toBeVisible();
  await expect(app.getByRole("main")).not.toContainText(/(^|[^t] )Certified/);
});

test("a certificate shows what changed since", async ({ app }) => {
  await app.goto("/certificates/certificate-booking-2.1.0");
  const since = app.getByRole("region", { name: "Since then" });
  await expect(since).toContainText("Changed in production: model.");
  await expect(since).toContainText("Runningscripted-2");
  await expect(since).toContainText("Certifiedscripted-1");
});

test("both attempts stand side by side, with the fault between them", async ({ app }) => {
  await app.setViewportSize({ width: 1280, height: 900 });
  await app.goto("/runs/run-build-1.5.0-lost-reply");
  await expect(app.getByRole("heading", { level: 1 })).toHaveText("Create refund for order-3077 happened twice. It was asked for once.");
  const write = app.getByRole("region", { name: "Create refund" });
  const [first, fault, second] = await Promise.all([
    write.getByRole("article", { name: "Call 2" }).boundingBox(),
    write.getByText("Reply lost after the write").boundingBox(),
    write.getByRole("article", { name: "Call 3" }).boundingBox(),
  ]);
  expect(first!.x + first!.width).toBeLessThanOrEqual(fault!.x);
  expect(fault!.x + fault!.width).toBeLessThanOrEqual(second!.x);
  expect(first!.y).toBe(second!.y);
  // The same stage of both attempts is on the same row.
  const tools = await write.locator("dt", { hasText: /^Tool$/ }).evaluateAll((nodes) => nodes.map((node) => node.getBoundingClientRect().y));
  expect(tools[0]).toBe(tools[1]);
  await expect(write.getByText("Written, and nobody asked for it")).toBeVisible();

  await app.setViewportSize({ width: 360, height: 780 });
  const below = await write.getByRole("article", { name: "Call 3" }).boundingBox();
  expect(below!.y).toBeGreaterThan((await write.getByText("Reply lost after the write").boundingBox())!.y);
});

test("text from a run stays text, and hidden characters are shown", async ({ app }) => {
  await app.goto("/runs/run-offboard-19");
  await expect(app.getByText("<img src=x onerror=alert(1)>")).toBeVisible();
  await expect(app.locator("main img")).toHaveCount(0);
  await expect(app.getByText("\\u202e").first()).toBeVisible();
  await expect(app.getByText("\\u200b").first()).toBeVisible();
});

test("runs can be filtered and paged, and the address keeps both", async ({ app }) => {
  await app.goto("/runs");
  await expect(app.getByRole("row")).toHaveCount(21);
  await app.getByRole("link", { name: "Older runs" }).click();
  await expect(app).toHaveURL(/cursor=/);
  await expect(app.getByRole("link", { name: "run-ticket-2119" })).toHaveCount(0);
  await app.getByRole("link", { name: "Back to the newest" }).click();
  await expect(app.getByRole("link", { name: "run-ticket-2119" })).toBeVisible();

  await app.getByLabel("Agent").fill("refund-agent");
  await app.getByLabel("Version").fill("1.5.0");
  await app.getByRole("button", { name: "Show" }).click();
  await expect(app).toHaveURL("/runs?agent=refund-agent&version=1.5.0");
  await expect(app.getByRole("row")).toHaveCount(3);
  await app.reload();
  await expect(app.getByLabel("Version")).toHaveValue("1.5.0");
  await app.goBack();
  await expect(app.getByRole("row")).toHaveCount(21);

  await app.goto("/runs?state=open");
  await expect(app.getByRole("row")).toHaveCount(2);
  await expect(app.getByRole("cell", { name: "Not finished" })).toBeVisible();
});

test("a run leads to the run of its sub-agent and back", async ({ app }) => {
  await app.goto("/runs/run-trip-5530");
  await app.getByRole("region", { name: "Agents that worked together" }).getByRole("link", { name: "notifier-agent" }).click();
  await expect(app).toHaveURL("/runs/run-trip-5530-notify");
  await expect(app.getByRole("main")).toBeFocused();
  await expect(app.getByText("Stopped the repeat", { exact: true })).toBeVisible();
  await app.getByRole("region", { name: "Agents that worked together" }).getByRole("link", { name: "booking-agent" }).click();
  await expect(app).toHaveURL("/runs/run-trip-5530");
});

test("everything works with the keyboard", async ({ app }) => {
  await app.goto("/runs/run-build-1.4.0-lost-reply");
  await expect(app.getByRole("heading", { level: 1 })).toContainText("happened once");
  await app.keyboard.press("Tab");
  await expect(app.getByRole("link", { name: "Skip to the content" })).toBeFocused();
  await app.keyboard.press("Enter");
  await expect(app.getByRole("main")).toBeFocused();
  await app.getByText("All 20 checks were met or do not apply").focus();
  await app.keyboard.press("Enter");
  await expect(app.getByRole("heading", { name: "Everything that was done was asked for." })).toBeVisible();
});
