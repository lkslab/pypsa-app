/**
 * Regression test for lkslab/pypsa-app#305. A long project name must truncate
 * inside the sidebar's project switcher instead of pushing the trigger past
 * the sidebar's right border and under the main header.
 *
 * Desktop rail only. Below 768px the sidebar is a Sheet and the switcher
 * never shares a row with the header.
 */
import { randomUUID } from "node:crypto"
import { expect, test } from "@playwright/test"

test("a long project name truncates inside the sidebar switcher", async ({ page, request }) => {
  // The bug report's own name with a unique suffix, long enough to overflow
  // the 256px rail on a stack that is never reset.
  const projectName = `Minimal PyPSA-Eur Validator Run ${randomUUID().slice(0, 8)}`

  const project = await request.post("/api/v1/projects/", { data: { name: projectName } })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }

  await page.goto(`/projects/${projectId}`)

  const trigger = page.getByRole("button", { name: "Switch project" })
  await expect(trigger).toContainText(projectName)

  // The trigger must end inside the rail's fixed width, not spill under the
  // main header's content.
  const sidebar = page.locator('[data-slot="sidebar-container"]')
  const sidebarBox = await sidebar.boundingBox()
  const triggerBox = await trigger.boundingBox()
  if (!sidebarBox || !triggerBox) throw new Error("sidebar or switcher trigger not rendered")
  expect(triggerBox.x + triggerBox.width).toBeLessThanOrEqual(sidebarBox.x + sidebarBox.width)

  // And it must end inside because the name span is clipped to an ellipsis,
  // not because the rail happened to fit the whole name.
  const name = trigger.locator("span.truncate")
  const { scrollWidth, clientWidth } = await name.evaluate((el) => ({
    scrollWidth: el.scrollWidth,
    clientWidth: el.clientWidth,
  }))
  expect(scrollWidth).toBeGreaterThan(clientWidth)
})
