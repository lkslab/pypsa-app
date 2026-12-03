/**
 * Browser journeys against the real compose stack.
 *
 * The stack is not started here on purpose. `make test-stack-up` owns its
 * lifecycle, so a failing journey never gets blamed on a boot timeout and a
 * warm stack can be re-run against for free. Point `PYPSA_APP_E2E_URL` at
 * another deployment to drive that one instead.
 */
import { defineConfig, devices } from "@playwright/test"
import path from "node:path"

/**
 * Where the `setup` project parks the logged-in session cookie. Journeys pick
 * it up through the `chromium` project's `use`. A journey that has to start
 * signed out (journey 1) opts back out with
 * `test.use({ storageState: { cookies: [], origins: [] } })`.
 */
export const STORAGE_STATE = path.join(__dirname, ".auth", "user.json")

export default defineConfig({
  testDir: ".",
  // One shared stack with one shared admin account, so journeys take turns.
  // Parallel workers would race each other's projects, runs and notifications.
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  timeout: 60_000,
  expect: { timeout: 15_000 },
  outputDir: "test-results/",
  reporter: [["list"], ["html", { outputFolder: "playwright-report", open: "never" }]],
  use: {
    baseURL: process.env.PYPSA_APP_E2E_URL ?? "http://localhost:8000",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [
    {
      name: "setup",
      testMatch: /helpers\/auth\.setup\.ts$/,
    },
    {
      name: "chromium",
      testMatch: /tests\/.*\.spec\.ts$/,
      dependencies: ["setup"],
      use: { ...devices["Desktop Chrome"], storageState: STORAGE_STATE },
    },
    {
      // Pixel baselines, run only in the pinned container of `make test-e2e-maps`.
      name: "maps",
      testMatch: /maps\/.*\.spec\.ts$/,
      dependencies: ["setup"],
      use: {
        ...devices["Desktop Chrome"],
        storageState: STORAGE_STATE,
        viewport: { width: 1280, height: 800 },
        reducedMotion: "reduce",
        launchOptions: { args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"] },
      },
    },
    {
      name: "screenshots",
      testMatch: /screenshots\/.*\.spec\.ts$/,
      use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } },
    },
  ],
})
