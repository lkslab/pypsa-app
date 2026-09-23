/**
 * Journey 2: make a project, launch a run in it, and watch it reach a terminal
 * state on the run page.
 *
 * The one journey that drives the whole execution chain from the browser, the
 * one-click project launcher, then snakedispatch, pixi and snakemake underneath,
 * watched as it reaches a terminal status on the run page. Provisioning the
 * workspace and submitting the run are agent-driven in the app now (no manual
 * run form), so the test drives those two through the API and keeps the
 * browser for what it uniquely proves - a live run reaching a terminal status
 * on screen. Authenticated by the `setup` project's storageState, which the
 * `chromium` project applies by default, so there is no sign-in step.
 */
import { expect, type Page, test } from "@playwright/test"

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

/** How long the workspace clone (a small fixture, no solve) gets to land. */
const WORKSPACE_TIMEOUT_MS = 2 * 60_000

/** Every label `RUN_STATUS_LABEL` can put in the badge (features/runs/status.tsx). */
const RUN_STATUS = /^(Queued|Preparing|Running|Completed|Failed|Error|Cancelled)$/

/** How often the badge is re-read while the run works. */
const POLL_INTERVAL_MS = 2_000

// The workspace clone and then the run both dwarf the 60s default from
// playwright.config.ts, so the test budget covers both waits plus overhead.
test.setTimeout(WORKSPACE_TIMEOUT_MS + RUN_TIMEOUT_MS + 2 * 60_000)

/**
 * Make a project (the one-click launcher), provision its workspace and submit
 * a run against `configfile`, all through the API - the storageState cookie
 * authorizes both. Returns the project and run id so the caller can hand back
 * to the browser and watch the run itself, in its project's run tab.
 */
async function launchRun(page: Page, configfile: string): Promise<{ projectId: string; runId: string }> {
  await page.goto("/projects")
  // The one-click launcher makes a project (auto-named) with an empty workspace
  // and drops us in it. Two New project buttons exist while the list is empty
  // (the header one and the one in the empty state).
  await page.getByRole("button", { name: "New project" }).first().click()
  await expect(page).toHaveURL(/\/projects\/[0-9a-f-]{36}/)

  const projectId = page.url().match(/\/projects\/([0-9a-f-]{36})/)?.[1]
  expect(projectId).toBeTruthy()

  // The launcher leaves the workspace empty, the assistant clones a workflow
  // into it on request now, so there is no manual run form to drive from the
  // browser. Provision the workspace and submit the run through the API, then
  // hand back to the browser to watch the run itself. The Accept header keeps
  // the SPA catch-all from answering these API calls with HTML. An empty body
  // clones DEFAULT_WORKFLOW (the fixture, set in compose/compose.test.yaml).
  const json = { Accept: "application/json", "Content-Type": "application/json" }
  const provision = await page.request.post(`/api/v1/projects/${projectId}/workspace`, {
    headers: json,
    data: {},
  })
  expect(provision.ok(), await provision.text()).toBeTruthy()

  // A provisioned project's clone is made by the workspace task, never by a run,
  // and a run started before it lands fails with no workflow clone. Poll the
  // workspace endpoint until it is ready.
  await expect
    .poll(
      async () => {
        const res = await page.request.get(`/api/v1/projects/${projectId}/workspace`)
        return res.ok() ? ((await res.json()).status as string) : "error"
      },
      { timeout: WORKSPACE_TIMEOUT_MS, intervals: [POLL_INTERVAL_MS] },
    )
    .toBe("ready")

  // The test stack registers exactly one backend (SNAKEDISPATCH_BACKENDS in
  // compose/compose.test.yaml). Resolve its id so the run names the backend the
  // way the API expects.
  const backendsRes = await page.request.get("/api/v1/runs/backends")
  expect(backendsRes.ok(), await backendsRes.text()).toBeTruthy()
  const backends = (await backendsRes.json()) as { id: string; name: string }[]
  const localBackend = backends.find((b) => b.name === "local")
  expect(localBackend, `no 'local' backend among ${backends.map((b) => b.name).join(", ")}`).toBeTruthy()

  // The workspace pins the workflow, so the run needs only its config and backend.
  const runRes = await page.request.post("/api/v1/runs/", {
    headers: json,
    data: { project_id: projectId, configfile, backend_id: localBackend!.id },
  })
  expect(runRes.ok(), await runRes.text()).toBeTruthy()
  const runId = (await runRes.json()).id as string
  expect(runId).toBeTruthy()

  return { projectId: projectId!, runId }
}

test("a run launched from a new project reaches completed", async ({ page }) => {
  const { projectId, runId } = await launchRun(page, CONFIGFILE)

  // The sidebar's run row opens the run in the bottom runs pane, and the pane's
  // Open run page reaches the same page a direct link would - drive it through
  // the row once here, since the other test just proves the URL.
  await page.goto(`/projects/${projectId}`)
  // `sidebar-inner` is the desktop branch only, same scoping as journey 3's
  // workspace test - the header crumb publishes the same project name as a
  // second element with role=link, so the row must be scoped to the rail.
  const sidebar = page.locator('[data-slot="sidebar-inner"]')
  await sidebar.getByRole("button", { name: "config.yaml" }).click()

  await expect(page.getByRole("tab", { name: "config.yaml" })).toBeVisible()
  await page.getByRole("button", { name: "Open run page" }).click()
  await expect(page).toHaveURL(new RegExp(`/projects/${projectId}/runs/${runId}`))

  // A live run opens on Logs. Overview is the section that stays quiet, which
  // keeps the status badge below the only thing on screen reading as a status.
  await page.getByRole("tab", { name: "Overview" }).click()

  // The routed page, not the whole shell. The app nests a <main> for the routed
  // outlet (components/shell/AppShell.tsx) inside the sidebar's own
  // (components/ui/sidebar.tsx), and the inner one is the run's page.
  const runPage = page.getByRole("main").last()
  // Scoped to the status badge: the run tab's status glyph (RunStatusDot) carries
  // an SVG <title> with the same label, so a bare getByText would match two nodes.
  const status = runPage.locator('[data-slot="badge"]').filter({ hasText: RUN_STATUS })

  await expect(status).toBeVisible()

  // Polled rather than `toHaveText(..., { timeout: RUN_TIMEOUT_MS })`, which
  // would sit out the whole budget (twice, with the CI retry) for a run that
  // reached Failed in thirty seconds. The budget is unchanged for a run that is
  // merely slow.
  const terminalFailures = ["Failed", "Error", "Cancelled"]
  await expect
    .poll(
      async () => {
        // Only a terminal label may abort the poll via `.catch`. A read that throws
        // (the badge detached mid-render, or the regex transiently matching two
        // nodes while React swaps it) means keep polling, as `toHaveText` would.
        const label = (await status.innerText().catch(() => "")).trim()
        if (terminalFailures.includes(label)) throw new Error(`the run ended ${label}, not Completed`)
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

  const runPage = page.getByRole("main").last()
  // Scoped to the status badge: the run tab's status glyph (RunStatusDot) carries
  // an SVG <title> with the same label, so a bare getByText would match two nodes.
  const status = runPage.locator('[data-slot="badge"]').filter({ hasText: RUN_STATUS })

  await expect(status).toBeVisible()

  // Same poll shape and budget as the completed test, but Failed is the wanted
  // terminal here and Completed joins the wrong-terminal set.
  const wrongTerminals = ["Completed", "Error", "Cancelled"]
  await expect
    .poll(
      async () => {
        const label = (await status.innerText().catch(() => "")).trim()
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
