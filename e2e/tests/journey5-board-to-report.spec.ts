/**
 * Journey 5: a figure on a solved network's Results board goes into a new report.
 * The unsolved fixture's board is empty, so the solved one is seeded through the API.
 */
import { randomUUID } from "node:crypto"
import { readFileSync } from "node:fs"
import path from "node:path"
import { expect, test } from "@playwright/test"

const FIXTURE = path.join(__dirname, "..", "fixtures", "network-solved.nc")
const IMPORT_TIMEOUT_MS = 120_000

test("a Results figure is added to a new report with its gist as caption", async ({
  page,
  request,
}) => {
  const suffix = randomUUID().slice(0, 8)
  const project = await request.post("/api/v1/projects/", { data: { name: `e2e-board-${suffix}` } })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }

  const stem = `e2e-solved-${suffix}`
  const upload = await request.post(`/api/v1/projects/${projectId}/networks/upload`, {
    multipart: {
      file: { name: `${stem}.nc`, mimeType: "application/x-netcdf", buffer: readFileSync(FIXTURE) },
    },
  })
  expect(upload.status(), await upload.text()).toBe(202)
  const recordPath = `networks/${stem}.record`
  await expect
    .poll(
      async () => {
        const response = await request.get(`/api/v1/projects/${projectId}/networks`)
        const { data } = (await response.json()) as { data: { path: string; state: string }[] }
        return data.find((e) => e.path === recordPath)?.state
      },
      { timeout: IMPORT_TIMEOUT_MS, intervals: [1_000] },
    )
    .toBe("ready")

  // The board the page will show, read to learn the first figure's gist.
  const boardResponse = await request.get(`/api/v1/projects/${projectId}/boards/network`, {
    params: { scope_id: recordPath },
  })
  expect(boardResponse.status(), await boardResponse.text()).toBe(200)
  const board = (await boardResponse.json()) as {
    figures: { title: string; gist: string | null }[]
  }
  const figure = board.figures.find((f) => f.gist)
  expect(figure, "the solved network's board has a figure with a gist").toBeDefined()

  await page.goto(`/projects/${projectId}/networks/${recordPath}`)
  const section = page.locator("section[id^='board-']", { hasText: figure!.title }).first()
  await expect(section.locator("canvas, svg").first()).toBeVisible({ timeout: 60_000 })

  await section.hover()
  await section.getByRole("button", { name: "Add to report" }).click()
  await page.getByRole("menuitem", { name: "Create report…" }).click()

  await expect(page.getByText(/^Added to /)).toBeVisible()

  const list = await request.get(`/api/v1/reports/`)
  const reports = (await list.json()) as { id: string; project_id: string }[]
  const mine = reports.filter((r) => r.project_id === projectId)
  expect(mine).toHaveLength(1)
  const report = await request.get(`/api/v1/reports/${mine[0].id}`)
  const { markdown } = (await report.json()) as { markdown: string }
  expect(markdown).toContain("::chart{")
  expect(markdown).toContain(figure!.gist!)
  expect(markdown).not.toContain("title=")
})
