/**
 * Regression: a long project name must truncate inside the sidebar's project
 * switcher instead of pushing the trigger past the sidebar's right border and
 * under the main header (lkslab/pypsa-app#305).
 *
 * The project is created through the API because seeding is not what this test
 * is about; both assertions are on what the app renders. Scoped to the desktop
 * rail: below 768px the sidebar is a Sheet and the switcher never shares a row
 * with the header.
 */
import { randomUUID } from "node:crypto"
import { expect, test } from "@playwright/test"

test("a long project name truncates inside the sidebar switcher", async ({ page, request }) => {
  // Unique name, because the stack is shared and never reset. The prefix is
  // the name from the bug report, long enough to overflow a 256px rail.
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
