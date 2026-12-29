import { accessible, expect, test } from "./app.ts";
import { examples } from "../../mock/api.ts";

test("the work graph shows every agent and a shared write", async ({ app }) => {
  await app.goto("/runs/run-trip-5530");
  const graph = app.getByRole("region", { name: "Agents that worked together" });
  await expect(graph).toContainText("booking-agent");
  await expect(graph).toContainText("notifier-agent");
  await expect(graph).toContainText("booking-auditor");
  await expect(app.getByRole("heading", { level: 1 })).toHaveText("Reserve room for trip-5530 happened twice. It was asked for once.");
  await expect(app.getByRole("region", { name: "Reserve room" })).toContainText(/Happened\s*twice/);
  await expect(app.getByRole("region", { name: "Send email" })).toContainText(/Happened\s*once/);
  await expect(graph).toContainText("Same write in more than one agent");
  await expect(graph).toContainText("reserve_room");
  await expect(graph.locator(".delegation-card")).toHaveCount(3);
  await graph.getByRole("link", { name: "notifier-agent" }).click();
  await expect(app).toHaveURL("/runs/run-trip-5530-notify");
  await expect(app.getByRole("main")).toBeFocused();
  await accessible(app);
  await app.goto("/runs/run-trip-5530");
  await app.screenshot({ path: "/tmp/plotarmor-ui-011.png", fullPage: true });
});

test("the drift page states the certified record, running record, differences, and next step", async ({ app }) => {
  await app.goto("/certificates/certificate-booking-2.1.0/drift");
  await expect(app.getByRole("heading", { level: 1 })).toHaveText("Drift from the certified version");
  await expect(app.getByRole("heading", { name: "What was certified" })).toBeVisible();
  await expect(app.getByRole("heading", { name: "What ran" })).toBeVisible();
  await expect(app.getByRole("heading", { name: "What differs" })).toBeVisible();
  await expect(app.getByRole("heading", { name: "What follows" })).toBeVisible();
  await expect(app.getByText("The model changed, but the version did not.")).toBeVisible();
  await expect(app.getByText("One difference needs attention.")).toBeVisible();
  await expect(app.getByText("One check shows a difference.")).toBeVisible();
  await expect(app.getByText("Behavior", { exact: true })).toBeVisible();
  await expect(app.getByText("Report made")).toHaveCount(0);
  await expect(app.getByText("Release the certified version again, or certify the changed version before use.")).toBeVisible();
  await app.screenshot({ path: "/tmp/plotarmor-ui-012.png", fullPage: true });
  await accessible(app);
});

test("the drift page uses the newest report and links older reports", async ({ app }) => {
  const reports = examples.drift_reports.filter((item) => item.certificate_id === "certificate-booking-2.1.0");
  const newer = { ...reports[0]!, report_id: "aa-good-2", created_at_ms: 200 };
  const older = { ...reports[0]!, report_id: "zz-good-1", created_at_ms: 100 };
  await app.route(/\/drift-reports\?/, (route) => route.fulfill({ json: { records: [newer, older], next_cursor: null } }));
  await app.goto("/certificates/certificate-booking-2.1.0/drift");
  await expect(app.getByText("Report made")).toBeVisible();
  await expect(app.getByText("1 earlier report:")).toBeVisible();
  await expect(app.getByRole("link", { name: "zz-good-1" })).toBeVisible();
  await app.getByRole("link", { name: "zz-good-1" }).click();
  await expect(app).toHaveURL(/report=zz-good-1/);
});

test("the drift page shows an empty folder", async ({ app }) => {
  await app.route(/\/drift-reports\?/, (route) => route.fulfill({ json: { records: [], next_cursor: null } }));
  await app.goto("/certificates/certificate-booking-2.1.0/drift");
  await expect(app.getByRole("heading", { level: 1 })).toHaveText("No drift report");
});
