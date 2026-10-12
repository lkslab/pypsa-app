/**
 * Journey 4: a report holds a paragraph and a chart directive, an edit saves,
 * and the selected chart's pill offers its actions.
 *
 * The project and its network are seeded through the API exactly like
 * journey 3 (the import is a background task the browser would only be
 * waiting on), and so is the report's own markdown. Typing a directive
 * through the slash menu is not what this journey is about. What it drives
 * through the browser is the rendered document itself: the paragraph as a
 * block, an edit landing in a save, the chart directive drawing a stored
 * chart live, and the pill's actions appearing once the chart is selected.
 * The chart itself is stored through `POST /projects/{id}/charts`, the same
 * route the assistant's `create_chart` tool mirrors.
 *
 * Authenticated by the `setup` project's storageState, which the `chromium`
 * project applies to both the browser and the `request` fixture, so the
 * seeding calls ride the same session the page does.
 */
import { randomUUID } from "node:crypto"
import { readFileSync } from "node:fs"
import path from "node:path"
import { expect, test, type APIRequestContext } from "@playwright/test"

/** Committed by `scripts/make_e2e_network.py`. A few buses, a few snapshots. */
const FIXTURE = path.join(__dirname, "..", "fixtures", "network.nc")

/** The import reads the file and extracts its metadata, so seconds, not minutes. */
const IMPORT_TIMEOUT_MS = 120_000
const POLL_INTERVAL_MS = 1_000

/** The subset of `TaskStatusResponse` this journey reads (schemas/task.py). */
interface TaskStatus {
  state: string
  error?: string | null
  result?: { status: string; error?: string | null } | null
}

/** The subset of a network listing entry this journey reads. */
interface NetworkEntry {
  path: string
  state: string
  name: string
  error?: string | null
}

/**
 * Upload the fixture into `projectId` under a unique file name and wait for it
 * to be a ready record, returning its listing entry.
 *
 * The record lands at `networks/<stem>.record`, and the unique stem keeps re-runs
 * on a shared stack apart.
 */
async function importFixtureNetwork(
  request: APIRequestContext,
  projectId: string,
  stem: string,
): Promise<NetworkEntry> {
  const upload = await request.post(`/api/v1/projects/${projectId}/networks/upload`, {
    multipart: {
      // The route gates on the extension (.nc/.h5/.xlsx) before it reads a byte.
      file: {
        name: `${stem}.nc`,
        mimeType: "application/x-netcdf",
        buffer: readFileSync(FIXTURE),
      },
    },
  })
  expect(upload.status(), await upload.text()).toBe(202)
  const { task_id: taskId } = (await upload.json()) as { task_id: string }

  let status: TaskStatus | undefined
  await expect
    .poll(
      async () => {
        const response = await request.get(`/api/v1/tasks/status/${taskId}`)
        if (response.status() !== 200) {
          throw new Error(
            `GET /api/v1/tasks/status/${taskId} answered ${response.status()}: ` +
              `${(await response.text()).slice(0, 500)}`,
          )
        }
        status = (await response.json()) as TaskStatus
        // FAILURE/REVOKED are terminal, so polling to timeout would only waste
        // the budget. Thrown with the payload for whoever reads the failure.
        if (status.state === "FAILURE" || status.state === "REVOKED") {
          throw new Error(`network import ended ${status.state}: ${JSON.stringify(status)}`)
        }
        return status.state
      },
      { timeout: IMPORT_TIMEOUT_MS, intervals: [POLL_INTERVAL_MS] },
    )
    .toBe("SUCCESS")
  if (status?.result && status.result.status !== "success") {
    throw new Error(`network import failed: ${status.result.error ?? "no reason given"}`)
  }

  // Filtered on this run's own record path, never counted or tested for emptiness.
  const recordPath = `networks/${stem}.record`
  let entry: NetworkEntry | undefined
  await expect
    .poll(
      async () => {
        const response = await request.get(`/api/v1/projects/${projectId}/networks`)
        expect(response.status(), await response.text()).toBe(200)
        const { data } = (await response.json()) as { data: NetworkEntry[] }
        entry = data.find((e) => e.path === recordPath)
        if (entry?.state === "failed") {
          throw new Error(`network conversion failed: ${entry.error ?? "no reason given"}`)
        }
        return entry?.state
      },
      { timeout: IMPORT_TIMEOUT_MS, intervals: [POLL_INTERVAL_MS] },
    )
    .toBe("ready")
  return entry as NetworkEntry
}

/** The subset of `ChartListItem` (schemas/charts.py) this journey reads. */
interface ChartItem {
  id: string
}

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

  // A generic statistics chart over the imported network. `installed_capacity`
  // needs no optimization results, so the fixture's unsolved network draws.
  const chartResponse = await request.post(`/api/v1/projects/${projectId}/charts`, {
    data: {
      recipe: "statistics",
      networks: [network.path],
      params: { metric: "installed_capacity", kind: "bar" },
    },
  })
  expect(chartResponse.status(), await chartResponse.text()).toBe(201)
  const { id: chartId } = (await chartResponse.json()) as ChartItem

  const markdown = `${paragraphText}\n\n::chart{id="${chartId.replaceAll("-", "")}"}`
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

  // The chart directive draws a stored chart live from its recipe.
  const chartNode = page.locator('[data-type="chartDirective"]')
  await expect(chartNode.locator("canvas")).toBeVisible()

  // Selecting the node reveals the pill. A stored chart has no edit action (it
  // changes by asking the assistant for another), so the pill carries export,
  // fullscreen and delete.
  await chartNode.click()
  await expect(page.getByRole("button", { name: "Download PNG" })).toBeVisible()
  await expect(page.getByRole("button", { name: "Fullscreen" })).toBeVisible()
  await expect(page.getByRole("button", { name: "Delete" })).toBeVisible()
})
