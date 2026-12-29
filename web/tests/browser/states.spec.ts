import { examples } from "../../mock/api.ts";
import { accessible, answers, expect, says, test } from "./app.ts";

const RUN = "/runs/run-ticket-2107";
const page = (records: unknown[]) => ({ records, next_cursor: null });

test("loading says what is loading", async ({ app }) => {
  await app.route(/\/v1\/passports/, () => new Promise(() => {}));
  await app.goto("/runs");
  await expect(app.getByRole("status")).toHaveText("Loading the runs");
});

test("an empty project says what to do first", async ({ app }) => {
  await answers(app, /^\/v1\//, 200, page([]));
  await app.goto("/");
  await expect(app.getByRole("heading", { name: "No agent has reported yet" })).toBeVisible();
  await accessible(app);
  await app.goto("/runs");
  await expect(app.getByRole("heading", { name: "No runs yet" })).toBeVisible();
  await app.goto("/results");
  await expect(app.getByRole("heading", { name: "No results yet" })).toBeVisible();
});

test("a filter that fits nothing is not an empty project", async ({ app }) => {
  await app.goto("/runs?agent=nobody");
  await expect(app.getByRole("heading", { name: "No run fits" })).toBeVisible();
});

test("a failure can be tried again", async ({ app }) => {
  let fail = true;
  await app.route(/\/passport$/, (route) => (fail ? route.fulfill({ status: 400, json: says("The run is being moved.") }) : route.fallback()));
  await app.goto(RUN);
  await expect(app.getByRole("alert")).toContainText("The run is being moved.");
  await accessible(app);
  fail = false;
  await app.getByRole("button", { name: "Try again" }).click();
  await expect(app.getByRole("heading", { level: 1 })).toContainText("happened once");
});

test("a service that is away is named as such", async ({ app }) => {
  await app.route(/\/v1\//, (route) => route.abort());
  await app.goto("/results");
  await expect(app.getByRole("heading", { name: "The service cannot be reached" })).toBeVisible({ timeout: 10_000 });
});

test("a run that is not there, or belongs to someone else", async ({ app }) => {
  await app.goto("/runs/run-of-someone-else");
  await expect(app.getByRole("alert")).toContainText("Not found");
  await expect(app.getByRole("alert")).toContainText("another project");
});

test("a key without the right is told what it needs", async ({ app }) => {
  await answers(app, /^\/v1\//, 403, says("This key has no scope “read”."));
  await app.goto("/runs");
  await expect(app.getByRole("alert")).toContainText("You may not see the runs");
  await expect(app.getByRole("button", { name: "Try again" })).toHaveCount(0);
  await accessible(app);
});

test("a key can be entered, is sent, and never gets into the address", async ({ app }) => {
  const sent: (string | undefined)[] = [];
  await app.route(/\/v1\//, (route) => {
    const key = route.request().headers()["authorization"];
    sent.push(key);
    return key === "Bearer pa-test-key" ? route.fallback() : route.fulfill({ status: 401, json: says("The key is missing or wrong.") });
  });
  await app.goto("/runs");
  await expect(app.getByText("The key is missing or wrong.")).toBeVisible();
  await accessible(app);
  await app.getByLabel(/API key/).fill("pa-test-key");
  await app.getByRole("button", { name: "Use this key" }).click();
  await expect(app.getByRole("row")).toHaveCount(21);
  expect(app.url()).not.toContain("pa-test-key");
  expect(sent).toContain("Bearer pa-test-key");
});

test("one part that fails does not hide the rest, and does not look like a pass", async ({ app }) => {
  await answers(app, /\/(result|receipts)$/, 400, says("The checks are not ready."));
  await app.goto(RUN);
  await expect(app.getByRole("heading", { level: 1 })).toContainText("tried twice and happened once");
  await expect(app.getByRole("definition").filter({ hasText: "Could not be read" })).toBeVisible();
  await expect(app.getByText("Nobody checked these statements against the records.")).toBeVisible();
  await expect(app.getByRole("main")).not.toContainText("Pass");
});

test("a certificate that cannot be verified is not called certified", async ({ app }) => {
  await answers(app, /:verify$/, 400, says("The key list cannot be read."));
  await app.goto("/certificates/certificate-refund-1.4.0");
  await expect(app.getByRole("heading", { level: 1 })).toHaveText("Not verified");
  await app.goto("/");
  await expect(app.getByRole("link", { name: "Version 1.4.0 Not verified" })).toBeVisible();
});

test("an answer in another shape is an error, not a half page", async ({ app }) => {
  await answers(app, /\/assessments\/.+/, 200, { hello: "world" });
  await app.goto("/results/assessment-refund-1.4.0");
  await expect(app.getByRole("alert")).toContainText("does not have the expected shape");
});

test("a new kind of value is shown by its name, and not as a pass", async ({ app }) => {
  const result = structuredClone(examples.results["run-ticket-2107"]!) as unknown as { verdict: string };
  result.verdict = "HOLD_FOR_REVIEW";
  await answers(app, /\/result$/, 200, result);
  await app.goto(RUN);
  await expect(app.getByRole("definition").filter({ hasText: "HOLD FOR REVIEW" })).toBeVisible();
});

test("an open run says so, and grows when new records arrive", async ({ app }) => {
  const id = "run-ticket-2119";
  let shown = 5;
  await app.route(/\/v1\/runs\/.+\/events/, (route) => route.fulfill({ json: page(examples.events[id]!.slice(0, shown)) }));
  await app.goto(`/runs/${id}`);
  await expect(app.getByRole("heading", { level: 1 })).toHaveText("This run is not finished.");
  await expect(app.getByRole("region", { name: "Create refund" })).toHaveCount(0);
  shown = 8;
  await expect(app.getByRole("region", { name: "Create refund" })).toBeVisible({ timeout: 10_000 });
  await expect(app.getByText("not read yet")).toBeVisible();
});

test("a long run says that it is cut", async ({ app }) => {
  const [first, second] = examples.events["run-ticket-2107"]!;
  await app.route(/\/events/, (route) => {
    const from = Number(new URL(route.request().url()).searchParams.get("cursor") ?? 0);
    const records = Array.from({ length: 200 }, (_, index) => (from + index === 0 ? first : { ...second, seq: from + index + 1 }));
    return route.fulfill({ json: { records, next_cursor: String(from + 200) } });
  });
  await app.goto(RUN);
  await expect(app.getByText("Only 10,000 of its records are here")).toBeVisible({ timeout: 15_000 });
});
