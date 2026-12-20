import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "./tests",
  fullyParallel: false,
  workers: 1,
  forbidOnly: Boolean(process.env.CI),
  retries: 0,
  reporter: [["list"], ["junit", { outputFile: "test-results/dashboard-junit.xml" }]],
  use: {
    baseURL: "http://127.0.0.1:3100",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [
    {
      name: "dashboard-browser",
      testMatch: /dashboard\/.*\.spec\.ts/,
      use: { ...devices["Desktop Chrome"] },
  },
    {
      name: "dashboard-mobile",
      testMatch: /dashboard\/.*\.spec\.ts/,
      use: { ...devices["Pixel 7"] },
    },
    {
      name: "system-e2e",
      testMatch: /e2e\/.*\.spec\.ts/,
      use: { ...devices["Desktop Chrome"] },
    },
  ],
  webServer: [
    {
      command: "npx wrangler dev --config worker/wrangler.toml --local --ip 127.0.0.1 --port 8787 --var AGENT_TOKEN:e2e-agent-token --var DASHBOARD_TOKEN:browser-test-token",
      url: "http://127.0.0.1:8787/",
      reuseExistingServer: !process.env.CI,
      timeout: 120_000,
    },
    {
      command: "npm run dev -- --hostname 127.0.0.1 --port 3100",
      url: "http://127.0.0.1:3100",
      reuseExistingServer: !process.env.CI,
      timeout: 120_000,
      env: {
        NEXT_PUBLIC_BRIDGE_WS_URL: "ws://127.0.0.1:8787",
        NEXT_PUBLIC_BRIDGE_DASHBOARD_TOKEN: "browser-test-token",
        NEXT_PUBLIC_BRIDGE_DEVICE_ID: "ubuntu-main",
      },
    },
  ],
});
