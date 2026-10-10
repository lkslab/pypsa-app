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
 * `POST /api/v1/projects/{id}/networks/upload` answers 202 with a task id. The
 * record lands in the workdir's `networks/` folder, so its project-relative
 * path is `networks/<stem>.record`. The unique stem keeps a re-run on a shared
 * stack from colliding with an earlier run's record.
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
  // Scoped to the rail, because the header crumb the page publishes for the same
  // project (features/workspace/WorkspaceShell.tsx) renders as a second element
  // with role=link and the same accessible name (components/ui/breadcrumb.tsx).
  // `sidebar-inner` is the desktop branch only. Below 768px the rail is a Sheet
  // that emits no such node, so a narrower viewport here would time out silently
  // instead of failing loudly.
  const sidebar = page.locator('[data-slot="sidebar-inner"]')
  // The switcher trigger is labelled "Switch project" and carries the name as text.
  await expect(sidebar.getByRole("button", { name: "Switch project" })).toContainText(projectName)
  await expect(sidebar.getByRole("button", { name: "Networks", exact: true })).toBeVisible()

  const outlineEntry = sidebar.getByRole("button", { name: networkName })
  await expect(outlineEntry).toBeVisible()

  // The tab's default lens is the map, and maplibre resolves its worker
  // script at runtime, invisible to the bundler. When it is missing from the
  // build maplibre swallows the 404 and the basemap sits blank, so pin the
  // worker request succeeding, never the external tile hosts.
  const workerScript = page.waitForResponse(
    (response) => response.url().includes("maplibre-gl-worker") && response.ok(),
  )
  await outlineEntry.click()

  // The tab strip, the tab, and the network's name on it. The tab's own
  // section bar is a second tablist, so pick the strip by the tab it holds.
  await expect(page).toHaveURL(new RegExp(`/projects/${projectId}/networks/${network.path}`))
  const networkTab = page.getByRole("tab", { name: networkName })
  await expect(page.getByRole("tablist").filter({ has: networkTab })).toBeVisible()
  await expect(networkTab).toBeVisible()
  expect((await workerScript).headers()["content-type"]).toContain("text/javascript")
})
