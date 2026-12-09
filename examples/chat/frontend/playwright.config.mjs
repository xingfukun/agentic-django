import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./tests",
  timeout: 120_000,
  expect: { timeout: 12_000 },
  workers: 1,
  use: {
    baseURL: `http://127.0.0.1:${process.env.AGENT_RUNTIME_EXAMPLE_PORT || 8127}`,
    launchOptions: { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE },
    trace: "retain-on-failure",
  },
});
