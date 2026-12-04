/**
 * Journey 4: a report holds a paragraph and a chart directive, an edit saves,
 * and the selected chart's pill offers its actions.
 *
 * The project and its network are seeded through the API exactly like
 * journey 3 (the import is a background task the browser would only be
 * waiting on), and so is the report's own markdown. Typing a directive
 * through the slash menu is not what this journey is about. What it drives
 * through the browser is the rendered document itself: the paragraph as a
 * block, an edit landing in a save, the inline chart directive drawing
 * live, and the pill's actions appearing once the chart is selected. The directive
 * carries the whole chart definition (`source`, `networks`, `query`), so no chart is
 * stored: it is written literally into the report's markdown.
 *
 * Authenticated by the `setup` project's storageState, which the `chromium`
 * project applies to both the browser and the `request` fixture, so the
 * seeding calls ride the same session the page does.
 */
import { randomUUID } from "node:crypto"
import { expect, test } from "@playwright/test"

import { importFixtureNetwork } from "../helpers/api"

test("a report's paragraph and chart render, an edit saves, and the chart pill appears on selection", async ({
  page,
  request,
}) => {
  // Unique names throughout, because the stack is shared and may already
  // hold projects, networks and reports from an earlier run of this suite or
  // of the integration suite.
  const suffix = randomUUID().slice(0, 8)
  const projectName = `e2e-report-${suffix}`
  const reportName = `e2e-report-${suffix}`
  const paragraphText = `Seeded paragraph ${suffix}.`

  const project = await request.post("/api/v1/projects/", { data: { name: projectName } })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }

  const network = await importFixtureNetwork(request, projectId, `e2e-network-${suffix}`)

  // A generic statistics chart over the imported network, written inline.
  // `installed_capacity` needs no optimization results, so the fixture's unsolved
  // network draws. Compact JSON in single quotes, as the backend writes it.
  const directive =
    `::chart{source="statistics" form="bar" networks='${JSON.stringify([network.path])}' ` +
    `query='${JSON.stringify({ metric: "installed_capacity" })}'}`
  const markdown = `${paragraphText}\n\n${directive}`
  const report = await request.post("/api/v1/reports/", {
    data: { name: reportName, project_id: projectId, markdown },
  })
  expect(report.status(), await report.text()).toBe(201)
  const { id: reportId } = (await report.json()) as { id: string }

  await page.goto(`/projects/${projectId}/reports/${reportId}`)
  await expect(page).toHaveURL(new RegExp(`/projects/${projectId}/reports/${reportId}`))

  // The paragraph renders as its own block in the document.
  const paragraph = page.locator(".report-doc .ProseMirror p", { hasText: paragraphText })
  await expect(paragraph).toBeVisible()

  // Typing lands in a save. The identity bar's beat goes quiet ("Saved")
  // again once the debounced PUT actually lands.
  const saved = page.waitForResponse(
    (res) =>
      res.request().method() === "PUT" &&
      res.url().includes(`/api/v1/reports/${reportId}`) &&
      res.ok(),
  )
  await paragraph.click()
  await page.keyboard.press("End")
  await page.keyboard.type(" Edited.")
  await saved
  await expect(page.getByText("Saved")).toBeVisible()
  await expect(page.locator(".report-doc .ProseMirror p", { hasText: "Edited." })).toBeVisible()

  // The inline directive draws the chart live from the network's record.
  const chartNode = page.locator('[data-type="chartDirective"]')
  await expect(chartNode.locator("canvas")).toBeVisible()

  // Selecting the node reveals the pill. The pill carries the
  // Edit-directive popover next to export, fullscreen and delete.
  await chartNode.click()
  await expect(page.getByRole("button", { name: "Download PNG" })).toBeVisible()
  await expect(page.getByRole("button", { name: "Fullscreen" })).toBeVisible()
  await expect(page.getByRole("button", { name: "Delete" })).toBeVisible()
})
