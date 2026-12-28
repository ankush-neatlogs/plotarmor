import { spawn } from "node:child_process";
import AxeBuilder from "@axe-core/playwright";
import { test as base, expect, type Page } from "@playwright/test";
import { examples } from "../../mock/api.ts";

/** Each worker has its own server on a free port, and stops it. The clock stands at the examples' time. */
export const test = base.extend<{ app: Page }, { address: string }>({
  address: [async ({}, use) => {
    const server = spawn(process.execPath, ["mock/server.ts"], { stdio: ["ignore", "pipe", "inherit"] });
    const address = await new Promise<string>((found) => server.stdout.on("data", (line) => found(String(line).match(/http\S+/)![0])));
    await use(address);
    server.kill();
  }, { scope: "worker" }],
  baseURL: async ({ address }, use) => use(address),
  app: async ({ page }, use) => {
    const problems: string[] = [];
    page.on("pageerror", (error) => problems.push(error.message));
    page.on("console", (message) => { if (/Content Security Policy|Refused to/.test(message.text())) problems.push(message.text()); });
    await page.clock.setFixedTime(examples.now_ms);
    await use(page);
    expect(problems).toEqual([]);
  },
});

export { expect };

export async function accessible(page: Page) {
  const { violations } = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"]).analyze();
  expect(violations.map((item) => `${item.id}: ${item.nodes.map((node) => node.target).join(" | ")}`)).toEqual([]);
}

/** Let one resource fail, or answer with something else. */
export const answers = (page: Page, path: RegExp, status: number, body: unknown) =>
  page.route((url) => path.test(url.pathname), (route) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) }));

export const says = (message: string) => ({ error: { message } });
