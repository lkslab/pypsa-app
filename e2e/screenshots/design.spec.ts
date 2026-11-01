/**
 * Captures the reference screenshots for DESIGN.md section 10 from a real
 * deploy. Not part of `make test-e2e` or CI, since it needs its own account
 * (a shared stack may not hold the runs data a reference screenshot wants)
 * and skips outright unless that account is handed in through env vars.
 */
import fs from "node:fs"
import path from "node:path"
import { expect, test } from "@playwright/test"

const SCREENSHOT_USER = process.env.PYPSA_APP_SCREENSHOT_USER
const SCREENSHOT_PASSWORD = process.env.PYPSA_APP_SCREENSHOT_PASSWORD

const OUTPUT_DIR = path.join(__dirname, "..", "..", "frontend", "screenshots")

test.skip(
  !SCREENSHOT_USER || !SCREENSHOT_PASSWORD,
  "set PYPSA_APP_SCREENSHOT_USER and PYPSA_APP_SCREENSHOT_PASSWORD",
)

test("capture design reference screenshots", async ({ page }) => {
  fs.mkdirSync(OUTPUT_DIR, { recursive: true })

  await page.addInitScript(() => {
    window.localStorage.setItem("pypsa-dev-banner-dismissed", "1")
  })

  await page.goto("/login")
  await page.getByLabel("Username or email").fill(SCREENSHOT_USER!)
  await page.getByLabel("Password", { exact: true }).fill(SCREENSHOT_PASSWORD!)
  await page.getByRole("button", { name: "Sign in", exact: true }).click()
  await expect(page.getByRole("link", { name: "PyPSA App" })).toBeVisible()

  const runsResponse = await page.request.get("/api/v1/runs/?limit=1", {
    headers: { Accept: "application/json" },
  })
  const runs = await runsResponse.json()
  const run = Array.isArray(runs?.data) ? runs.data[0] : undefined
  const runId: string | undefined = run?.id
  const projectId: string | undefined = run?.project_id

  const routes: { route: string; stem: string }[] = [{ route: "/projects", stem: "projects" }]
  if (runId && projectId) {
    routes.push({ route: `/projects/${projectId}/runs/${runId}`, stem: "runs-runId" })
  } else {
    test.info().annotations.push({
      type: "skip",
      description: "deploy has no run, so runs-runId was not captured",
    })
  }

  for (const { route, stem } of routes) {
    for (const colorScheme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme })
      await page.goto(route)
      await page.waitForLoadState("networkidle")
      await page.screenshot({
        path: path.join(OUTPUT_DIR, `${stem}-${colorScheme}.png`),
        fullPage: false,
      })
      // The Settings dialog opens from the sidebar over the projects list.
      if (stem === "projects") {
        await page.getByRole("button", { name: "Settings" }).click()
        await page.getByRole("dialog", { name: "Settings" }).waitFor()
        await page.screenshot({
          path: path.join(OUTPUT_DIR, `settings-${colorScheme}.png`),
          fullPage: false,
        })
        await page.keyboard.press("Escape")
      }
    }
  }
})
