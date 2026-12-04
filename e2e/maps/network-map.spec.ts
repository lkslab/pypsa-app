/** Map scene: the fixture network, run only in the pinned container of `make test-e2e-maps`. */
import { randomUUID } from "node:crypto"
import path from "node:path"
import { expect, test } from "@playwright/test"

import { importFixtureNetwork } from "../helpers/api"

const STYLE_PATH = path.join(__dirname, "map.css")

test("the network map draws the fixture network", async ({ page, request }) => {
  const suffix = randomUUID().slice(0, 8)

  const project = await request.post("/api/v1/projects/", { data: { name: `e2e-map-${suffix}` } })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }
  const network = await importFixtureNetwork(request, projectId, `e2e-map-network-${suffix}`)

  await page.addInitScript(() => {
    window.localStorage.setItem("pypsa-basemap", '{"state":{"basemap":"none"},"version":0}')
    window.localStorage.setItem("pypsa-dev-banner-dismissed", "1")
  })

  await page.goto(`/projects/${projectId}/networks/${network.path}`)
  await page.getByRole("tab", { name: "Map", exact: true }).click()
  // The map mounts before the network loads, so idle alone can match an empty map.
  await expect(page.getByText("Installed Capacity", { exact: true })).toBeVisible({
    timeout: 45_000,
  })
  const mapRoot = page.locator('[data-map-idle="true"]')
  await expect(mapRoot).toBeVisible({ timeout: 45_000 })

  await page.mouse.move(0, 0)
  await expect(mapRoot).toHaveScreenshot("network-map.png", { stylePath: STYLE_PATH })
})
