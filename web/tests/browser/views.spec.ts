import { accessible, expect, test } from "./app.ts";

test("the work graph shows every agent and a shared write", async ({ app }) => {
  await app.goto("/runs/run-trip-5530");
  const graph = app.getByRole("region", { name: "Agents that worked together" });
  await expect(graph).toContainText("booking-agent");
  await expect(graph).toContainText("notifier-agent");
  await expect(graph).toContainText("booking-auditor");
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
