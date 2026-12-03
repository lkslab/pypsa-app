/** Map scene: a `geometry` choropleth input layer, with the container and readiness signal of `network-map.spec.ts`. */
import { randomUUID } from "node:crypto"
import { readFileSync } from "node:fs"
import path from "node:path"
import { expect, test } from "@playwright/test"

import { cloneFixtureWorkflow } from "../helpers/api"

const STYLE_PATH = path.join(__dirname, "map.css")
const REGIONS = path.join(__dirname, "..", "fixtures", "regions.geojson")
const REGIONS_PATH = "inputs/regions.geojson"

// The workflow clone dwarfs the 60s default from playwright.config.ts.
test.setTimeout(4 * 60_000)

test("an input layer draws a choropleth of the uploaded regions", async ({ page, request }) => {
  const project = await request.post("/api/v1/projects/", {
    data: { name: `e2e-input-map-${randomUUID().slice(0, 8)}` },
  })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }
  await cloneFixtureWorkflow(request, projectId)

  const upload = await request.post(`/api/v1/projects/${projectId}/workdir/files`, {
    multipart: {
      path: REGIONS_PATH,
      file: {
        name: "regions.geojson",
        mimeType: "application/geo+json",
        buffer: readFileSync(REGIONS),
      },
    },
  })
  expect(upload.status(), await upload.text()).toBe(201)

  const entry = await request.post(
    `/api/v1/projects/${projectId}/boards/map/entries?scope_id=${projectId}`,
    {
      data: {
        title: "Regional demand",
        definition: {
          source: "geometry",
          form: "choropleth",
          files: [REGIONS_PATH],
          query: { value: "demand", unit: "MW" },
        },
      },
    },
  )
  expect(entry.status(), await entry.text()).toBe(200)

  await page.addInitScript(() => {
    window.localStorage.setItem("pypsa-basemap", '{"state":{"basemap":"none"},"version":0}')
    window.localStorage.setItem("pypsa-dev-banner-dismissed", "1")
  })

  await page.goto(`/projects/${projectId}/map`)
  // The layer panel is a sheet that starts closed on this narrow stage.
  await page.getByRole("button", { name: "Show layers" }).click()
  const row = page.getByRole("listitem").filter({ hasText: "Regional demand" })
  await expect(row.getByText("MW", { exact: true })).toBeVisible({ timeout: 60_000 })
  await page.getByRole("button", { name: "Close layers" }).click()
  const mapRoot = page.locator('[data-map-idle="true"]')
  await expect(mapRoot).toBeVisible({ timeout: 45_000 })

  await page.mouse.move(0, 0)
  await expect(mapRoot).toHaveScreenshot("input-layer-map.png", { stylePath: STYLE_PATH })
})
