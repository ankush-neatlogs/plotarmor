// Runs that the examples do not have: events out of order, many calls, calls at the same time.
import { examples } from "../../mock/api.ts";
import type { Event } from "../../src/api/types.ts";
import { accessible, expect, test } from "./app.ts";

const RUN = "run-build-1.4.0-lost-reply";
const events = examples.events[RUN]!;
type Page = import("@playwright/test").Page;

/** Serve these events in pages of 200, like the service. */
const serve = (app: Page, all: readonly Event[]) =>
  app.route(/\/events\?/, (route) => {
    const from = Number(new URL(route.request().url()).searchParams.get("cursor") ?? 0);
    const next = from + 200;
    return route.fulfill({ json: { records: all.slice(from, next), next_cursor: next < all.length ? String(next) : null } });
  });

test("events that arrive in another order make the same page", async ({ app }) => {
  await app.goto(`/runs/${RUN}`);
  await expect(app.getByRole("heading", { level: 1 })).toContainText("tried twice and happened once");
  const wanted = await app.getByRole("main").innerText();
  await serve(app, events.toReversed());
  await app.reload();
  await expect(app.getByRole("heading", { level: 1 })).toContainText("tried twice and happened once");
  expect(await app.getByRole("main").innerText()).toBe(wanted);
});

test("a real gap is shown where it is", async ({ app }) => {
  await serve(app, events.filter((event) => event.seq !== 9).toReversed());
  await app.goto(`/runs/${RUN}`);
  await expect(app.getByRole("heading", { level: 1 })).toHaveText("A part of this run is missing.");
  await expect(app.getByText("Record 9 is missing.")).toBeVisible();
  await expect(app.getByRole("region", { name: "Create refund" })).toContainText("Happenedunknown");
});

test("calls at the same time are not called a retry", async ({ app }) => {
  const at = (seq: number) => events.find((event) => event.seq === seq)!;
  const order = [1, 2, 7, 8, 12, 13, 14, 9, 10, 15, 16, 17, 18];
  await serve(app, order.map((seq, index) => ({ ...at(seq), seq: index + 1, at_ms: at(1).at_ms! + index * 10 })));
  await app.goto(`/runs/${RUN}`);
  const write = app.getByRole("region", { name: "Create refund" });
  await expect(write).toContainText("At the same time");
  await expect(write).toContainText("Call 2 began before call 1 had ended.");
  await expect(write.getByRole("article", { name: "Call 1" })).toContainText("Broken on purpose: reply lost after the write.");
  await expect(write).not.toContainText("later, call 2");
  if (process.env.SHOTS) await write.screenshot({ path: `${process.env.SHOTS}/parallel-l1280.png` });
});

test("a fault that was followed by no other attempt is still shown", async ({ app }) => {
  await serve(app, events.filter((event) => event.seq < 12 || event.seq > 14).map((event, index) => ({ ...event, seq: index + 1 })));
  await app.goto(`/runs/${RUN}`);
  await expect(app.getByRole("region", { name: "Create refund" })).toContainText("Broken on purpose: reply lost after the write.");
});

test("a run with a thousand calls opens, and its last record can be reached", async ({ app }) => {
  test.setTimeout(90_000); // recording a trace of so large a page is slow, not the page
  const [start, , , call, result] = events;
  const calls = Array.from({ length: 1_000 }, (_, i) => [
    { ...call!, body: { ...call!.body, call_id: `c${i}`, arguments: { state: "complete", value: { order_id: `order-${i}` }, removed: [], sha256: null } } },
    { ...result!, body: { ...result!.body, call_id: `c${i}` } },
  ]).flat();
  const all = [start!, ...calls, events.at(-1)!].map((event, index) => ({ ...event, seq: index + 1, at_ms: start!.at_ms! + index })) as Event[];
  await serve(app, all);
  await app.goto(`/runs/${RUN}#event-2002`);
  await expect(app.locator("#event-2002")).toHaveAttribute("open", "", { timeout: 60_000 });
  await expect(app.locator("#event-2002")).toBeInViewport();
  await expect(app.getByText("Call 1000", { exact: true })).toBeAttached();
});

test("going from one run to another never shows the records of the first under the name of the second", async ({ app }) => {
  await app.goto("/runs/run-trip-5530-notify");
  await expect(app.getByRole("region", { name: "Send email" })).toBeVisible();
  await app.getByRole("region", { name: "Agents that worked together" }).getByRole("link", { name: "booking-agent" }).click();
  await expect(app.getByRole("region", { name: "Reserve room" })).toBeVisible();
  // Its passport is known by now, but its events are read again and do not come.
  await app.route(/\/runs\/run-trip-5530-notify\/events/, () => new Promise(() => {}));
  await app.clock.setFixedTime(examples.now_ms + 3_600_000);
  await app.getByRole("link", { name: "Open the run of the sub-agent" }).first().click();
  await expect(app).toHaveURL("/runs/run-trip-5530-notify");
  await expect(app.getByText("notifier-agent").first()).toBeVisible();
  await expect(app.getByText("Please book garden-2 for tonight")).toHaveCount(0);
  await accessible(app);
});
