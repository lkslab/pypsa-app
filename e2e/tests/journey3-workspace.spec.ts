/**
 * Journey 3: a seeded network opens as a tab in the workspace of the project
 * that holds it.
 *
 * The network is put on the stack through the public API rather than through the
 * upload dialog, because seeding is not what this journey is about, and the
 * import is a background task whose progress the browser would only be waiting
 * on. Every assertion below is still about what the app renders.
 *
 * Authenticated by the `setup` project's storageState, which the `chromium`
 * project applies to both the browser and the `request` fixture, so the seeding
 * calls ride the same session the page does.
 */
import { randomUUID } from "node:crypto"
import { expect, test } from "@playwright/test"

import { importFixtureNetwork } from "../helpers/api"

test("a network opens as a tab in its project", async ({ page, request }) => {
  // Unique names throughout, because the stack is shared and may already hold
  // projects and networks from an earlier run of this suite or of the
  // integration suite.
  const suffix = randomUUID().slice(0, 8)
  const projectName = `e2e-workspace-${suffix}`
  const networkStem = `e2e-network-${suffix}`

  const project = await request.post("/api/v1/projects/", { data: { name: projectName } })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }

  // The listing's name is what every surface labels the network with. The
  // unique upload stem makes it identify this run's record on a shared stack.
  const network = await importFixtureNetwork(request, projectId, networkStem)
  const networkName = network.name

  // No count or emptiness is asserted, other rows are expected.
  await page.goto("/projects")
  await page.getByPlaceholder("Search projects…").fill(projectName)
  await page.getByRole("table").getByText(projectName, { exact: true }).click()
  await expect(page).toHaveURL(new RegExp(`/projects/${projectId}`))

  // The outline sidebar names the project it is on and lists what it holds.
  // `sidebar-inner` is the desktop branch only. Below 768px the rail is a Sheet
  // that emits no such node, so a narrower viewport here would time out silently
  // instead of failing loudly.
  const sidebar = page.locator('[data-slot="sidebar-inner"]')
  // The switcher trigger is labelled "Switch project" and carries the name as text.
  await expect(sidebar.getByRole("button", { name: "Switch project" })).toContainText(projectName)
  await expect(sidebar.getByRole("button", { name: "Networks", exact: true })).toBeVisible()

  const outlineEntry = sidebar.getByRole("button", { name: networkName })
  await expect(outlineEntry).toBeVisible()

  await outlineEntry.click()

  // The tab strip, the tab, and the network's name on it. The tab's own
  // section bar is a second tablist, so pick the strip by the tab it holds.
  await expect(page).toHaveURL(new RegExp(`/projects/${projectId}/networks/${network.path}`))
  const networkTab = page.getByRole("tab", { name: networkName })
  await expect(page.getByRole("tablist").filter({ has: networkTab })).toBeVisible()
  await expect(networkTab).toBeVisible()

  // The tab opens on Results, so switch to the map. maplibre resolves its worker
  // script at runtime, invisible to the bundler. When it is missing from the
  // build maplibre swallows the 404 and the basemap sits blank, so pin the
  // worker request succeeding, never the external tile hosts.
  const workerScript = page.waitForResponse(
    (response) => response.url().includes("maplibre-gl-worker") && response.ok(),
  )
  await page.getByRole("tab", { name: "Map", exact: true }).click()
  expect((await workerScript).headers()["content-type"]).toContain("text/javascript")
})
