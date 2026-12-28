import { defineConfig } from "@playwright/test";

// The tests use the production build, served with the policy of the service. Each worker starts its own
// server on a free port: see tests/browser/app.ts.
export default defineConfig({
  testDir: "tests/browser",
  fullyParallel: true,
  forbidOnly: Boolean(process.env.CI),
  reporter: "list",
  use: { channel: "chrome", timezoneId: "UTC", locale: "en-GB", trace: "retain-on-failure" },
});
