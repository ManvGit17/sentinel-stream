import { defineConfig, devices } from "@playwright/test";

// Run by `make e2e`, which prepares the stack and passes the address and the login.
export default defineConfig({
  testDir: "./e2e",
  timeout: 390_000, // the incident alone may take 240 s
  workers: 1,
  reporter: [["list"]],
  outputDir: "test-results",
  use: {
    baseURL: process.env.BASE_URL ?? "http://127.0.0.1:3100",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
