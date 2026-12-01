/**
 * Journey 2: make a project, launch a run in it, and watch it reach a terminal
 * state on the run page.
 *
 * The one journey that drives the whole execution chain from the browser, the
 * one-click project launcher, then runner, pixi and snakemake underneath,
 * watched as it reaches a terminal status on the run page. Provisioning the
 * workflow and submitting the run are agent-driven in the app now (no manual
 * run form), so the test drives those two through the API and keeps the
 * browser for what it uniquely proves - a live run reaching a terminal status
 * on screen. Authenticated by the `setup` project's storageState, which the
 * `chromium` project applies by default, so there is no sign-in step.
 */
import { expect, type Locator, type Page, test } from "@playwright/test"

/** The fixture workflow's happy-path config. `config/fail.yaml` is the other one. */
const CONFIGFILE = "config/config.yaml"

/** Makes the fixture workflow's `write_output` rule exit 1 on purpose. */
const FAIL_CONFIGFILE = "config/fail.yaml"

/**
 * How long the run gets to reach a terminal status.
 *
 * The fixture workflow ships no pixi.lock on purpose, so the first run on a cold
 * stack pays a full conda solve before snakemake even starts, minutes not
 * seconds. Same budget as `RUN_TIMEOUT` in `tests/integration/test_runs.py`.
 */
const RUN_TIMEOUT_MS = 10 * 60_000

/** How long the workflow clone (a small fixture, no solve) gets to land. */
const WORKFLOW_TIMEOUT_MS = 2 * 60_000

/**
 * Every label `RUN_STATUS_LABEL` can put on the strip tab's status glyph
 * (components/shell/TabStrip.tsx), optionally followed by `: <status reason>`.
 */
const RUN_STATUS = /^(Queued|Preparing|Running|Completed|Failed|Error|Cancelled)(: .*)?$/

/** How often the glyph is re-read while the run works. */
const POLL_INTERVAL_MS = 2_000

// The workflow clone and then the run both dwarf the 60s default from
// playwright.config.ts, so the test budget covers both waits plus overhead.
test.setTimeout(WORKFLOW_TIMEOUT_MS + RUN_TIMEOUT_MS + 2 * 60_000)

/**
 * Make a project (the one-click launcher), clone its workflow and submit
 * a run against `configfile`, all through the API - the storageState cookie
 * authorizes both. Returns the project and run id so the caller can hand back
 * to the browser and watch the run itself, in its project's run tab.
 */
async function launchRun(
  page: Page,
  configfile: string,
): Promise<{ projectId: string; runId: string }> {
  await page.goto("/projects")
  // The one-click launcher makes a project (auto-named) with no workflow yet
  // and drops us in it. Two New project buttons exist while the list is empty
  // (the header one and the one in the empty state).
  await page.getByRole("button", { name: "New project" }).first().click()
  await expect(page).toHaveURL(/\/projects\/[0-9a-f-]{36}/)

  const projectId = page.url().match(/\/projects\/([0-9a-f-]{36})/)?.[1]
  expect(projectId).toBeTruthy()

  // The launcher leaves the project with no workflow, the assistant clones one
  // into it on request now, so there is no manual run form to drive from the
  // browser. Clone the workflow and submit the run through the API, then
  // hand back to the browser to watch the run itself. The Accept header keeps
  // the SPA catch-all from answering these API calls with HTML. The fixture git
  // server's workflow is named by URL, an empty body would clone the default
  // model from GitHub.
  const json = { Accept: "application/json", "Content-Type": "application/json" }
  const clone = await page.request.post(`/api/v1/projects/${projectId}/workflow`, {
    headers: json,
    data: { workflow: "http://gitserver/workflow.git", ref: "main" },
  })
  expect(clone.ok(), await clone.text()).toBeTruthy()

  // A provisioned project's checkout is made by the workflow task, never by a
  // run, and a run started before it lands fails with no workflow clone. Poll
  // the workflow endpoint until it is ready.
  await expect
    .poll(
      async () => {
        const res = await page.request.get(`/api/v1/projects/${projectId}/workflow`)
        return res.ok() ? ((await res.json()).status as string) : "error"
      },
      { timeout: WORKFLOW_TIMEOUT_MS, intervals: [POLL_INTERVAL_MS] },
    )
    .toBe("ready")

  // The app registers its own `local` backend sentinel regardless of what
  // compose/backends.yaml declares. Resolve its id so the run names the
  // backend the way the API expects.
  const backendsRes = await page.request.get("/api/v1/runs/backends")
  expect(backendsRes.ok(), await backendsRes.text()).toBeTruthy()
  const backends = (await backendsRes.json()) as { id: string; name: string }[]
  const localBackend = backends.find((b) => b.name === "local")
  expect(
    localBackend,
    `no 'local' backend among ${backends.map((b) => b.name).join(", ")}`,
  ).toBeTruthy()

  // The project already has its workflow, so the run needs only its config and backend.
  const runRes = await page.request.post("/api/v1/runs/", {
    headers: json,
    data: { project_id: projectId, configfile, backend_id: localBackend!.id },
  })
  expect(runRes.ok(), await runRes.text()).toBeTruthy()
  const runId = (await runRes.json()).id as string
  expect(runId).toBeTruthy()

  return { projectId: projectId!, runId }
}

/**
 * The active strip tab's status glyph (RunStatusDot), the run pane's only
 * status indicator. Scoped to the tab strip: the sidebar explorer lists the
 * same run with its own glyph.
 */
function runStatusGlyph(page: Page): Locator {
  return page
    .locator('[data-tabstrip] [role="tab"][aria-selected="true"] svg[role="img"]')
    .and(page.getByRole("img", { name: RUN_STATUS }))
}

/**
 * The glyph's status label, its status reason stripped. A read that throws (the
 * glyph detached mid-render) returns "" so the poll keeps going, as
 * `toHaveText` would.
 */
async function readStatus(status: Locator): Promise<string> {
  const label = await status
    .getAttribute("aria-label", { timeout: POLL_INTERVAL_MS })
    .catch(() => null)
  return (label ?? "").split(":")[0].trim()
}

test("a run launched from a new project reaches completed", async ({ page }) => {
  const { projectId, runId } = await launchRun(page, CONFIGFILE)

  // The bare project route is the full-width chat now (the overview page is
  // gone), so the run page is reached by its own URL.
  await page.goto(`/projects/${projectId}/runs/${runId}`)

  await expect(page).toHaveURL(new RegExp(`/projects/${projectId}/runs/${runId}`))

  // A live run opens on Execution, the finished one on Overview.
  await page.getByRole("tab", { name: "Overview" }).click()

  const status = runStatusGlyph(page)
  await expect(status).toBeVisible()

  // Polled rather than `toHaveText(..., { timeout: RUN_TIMEOUT_MS })`, which
  // would sit out the whole budget (twice, with the CI retry) for a run that
  // reached Failed in thirty seconds. The budget is unchanged for a run that is
  // merely slow.
  const terminalFailures = ["Failed", "Error", "Cancelled"]
  await expect
    .poll(
      async () => {
        // Only a terminal label may abort the poll.
        const label = await readStatus(status)
        if (terminalFailures.includes(label))
          throw new Error(`the run ended ${label}, not Completed`)
        return label
      },
      { timeout: RUN_TIMEOUT_MS, intervals: [POLL_INTERVAL_MS] },
    )
    .toBe("Completed")
})

test("a failing run names the failing rule on the Overview", async ({ page }) => {
  const { projectId, runId } = await launchRun(page, FAIL_CONFIGFILE)

  await page.goto(`/projects/${projectId}/runs/${runId}`)
  await page.getByRole("tab", { name: "Overview" }).click()

  // The routed page, not the whole shell. The app nests a <main> for the routed
  // outlet (components/shell/AppShell.tsx) inside the sidebar's own
  // (components/ui/sidebar.tsx), and the inner one is the run's page.
  const runPage = page.getByRole("main").last()
  const status = runStatusGlyph(page)

  await expect(status).toBeVisible()

  // Same poll shape and budget as the completed test, but Failed is the wanted
  // terminal here and Completed joins the wrong-terminal set.
  const wrongTerminals = ["Completed", "Error", "Cancelled"]
  await expect
    .poll(
      async () => {
        const label = await readStatus(status)
        if (wrongTerminals.includes(label)) throw new Error(`the run ended ${label}, not Failed`)
        return label
      },
      { timeout: RUN_TIMEOUT_MS, intervals: [POLL_INTERVAL_MS] },
    )
    .toBe("Failed")

  // The Overview's failure banner names the rule and shows the job's error
  // message, and offers a way into the job that failed. The message is
  // Snakemake's own job-error notice (the shell's stderr goes only to the
  // console log, not the run's structured error_message). The Jobs tab is not
  // opened here - the component tests already prove that tab.
  await expect(runPage.getByText("write_output", { exact: true })).toBeVisible()
  await expect(runPage.getByText("Error in rule write_output")).toBeVisible()
  await expect(runPage.getByRole("button", { name: "Show job" })).toBeVisible()
})
