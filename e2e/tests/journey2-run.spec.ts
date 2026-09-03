/**
 * Journey 2: make a project, launch a run in it, and watch it reach completed.
 *
 * The one journey that drives the whole execution chain from the browser: the
 * project dialog, the run form, then snakedispatch, pixi and snakemake
 * underneath. Authenticated by the `setup` project's storageState, which the
 * `chromium` project applies by default, so there is no sign-in step here.
 */
import { randomUUID } from "node:crypto"
import { expect, test } from "@playwright/test"

/**
 * The fixture workflow the git server in `compose/compose.test.yaml` publishes,
 * addressed by its compose service name so the API and the snakedispatch
 * container can both clone it. Mirrors `FIXTURE_WORKFLOW_URL` in
 * `tests/integration/conftest.py`.
 */
const FIXTURE_WORKFLOW_URL = "http://gitserver/workflow.git"

/** The fixture workflow's happy-path config. `config/fail.yaml` is the other one. */
const CONFIGFILE = "config/config.yaml"

/**
 * How long the run gets to reach "Completed".
 *
 * The fixture workflow ships no pixi.lock on purpose, so the first run on a cold
 * stack pays a full conda solve before snakemake even starts, minutes not
 * seconds. Same budget as `RUN_TIMEOUT` in `tests/integration/test_runs.py`.
 */
const RUN_TIMEOUT_MS = 10 * 60_000

/** Every label `RUN_STATUS_LABEL` can put in the badge (features/runs/status.tsx). */
const RUN_STATUS = /^(Queued|Preparing|Running|Completed|Failed|Error|Cancelled)$/

/** The labels of the states a run never leaves again, minus the wanted one. */
const TERMINAL_FAILURES = ["Failed", "Error", "Cancelled"]

/** How often the badge is re-read while the run works. */
const POLL_INTERVAL_MS = 2_000

// The wait for the run dwarfs the 60s default from playwright.config.ts.
test.setTimeout(RUN_TIMEOUT_MS + 2 * 60_000)

test("a run launched from a new project reaches completed", async ({ page }) => {
  // Unique, because the stack is shared and may already be warm with projects
  // from an earlier run of this suite or of the integration suite.
  const projectName = `e2e-run-${randomUUID().slice(0, 8)}`

  await page.goto("/projects")
  // Two Create project buttons exist while the list is empty (the header one and
  // the one in the empty state), and a cold stack has an empty list.
  await page.getByRole("button", { name: "Create project" }).first().click()

  // The trigger buttons behind the dialog share its "Create project" title and
  // submit label, so the submit click is scoped to the dialog itself.
  const createProjectDialog = page.getByRole("dialog")
  await expect(createProjectDialog.getByRole("heading", { name: "Create project" })).toBeVisible()
  await page.getByLabel("Name", { exact: true }).fill(projectName)
  await createProjectDialog.getByRole("button", { name: "Create project" }).click()

  // The project is real once the list it was added to shows it. No count is
  // asserted, because a warm stack holds other people's projects too.
  await expect(page.getByRole("table").getByText(projectName, { exact: true })).toBeVisible()

  await page.getByRole("link", { name: "Runs" }).click()
  await expect(page).toHaveURL(/\/runs$/)
  await page.getByRole("button", { name: "Launch run" }).first().click()

  // The trigger button behind the dialog shares its "Launch run" title and
  // submit label, so the submit click is scoped to the dialog itself.
  const launchRunDialog = page.getByRole("dialog")
  await expect(launchRunDialog.getByRole("heading", { name: "Launch run" })).toBeVisible()

  // The project picker is a combobox with its own search box, so the project is
  // found by name rather than by position in a list a warm stack shares.
  await page.getByLabel("Project", { exact: true }).click()
  await page.getByPlaceholder("Search…").fill(projectName)
  await page.getByRole("option", { name: projectName }).click()

  await page.getByLabel(/^Workflow repository/).fill(FIXTURE_WORKFLOW_URL)
  await page.getByLabel("Config file", { exact: true }).fill(CONFIGFILE)

  // The test stack registers exactly one backend (SNAKEDISPATCH_BACKENDS in
  // compose/compose.test.yaml), so the form states which one it will use instead
  // of offering a picker, and the API resolves the sole backend itself. A stack
  // with more than one would render a Backend select here instead.
  await expect(page.getByText("Runs on local.")).toBeVisible()

  await launchRunDialog.getByRole("button", { name: "Launch run" }).click()

  // Submitting waits on snakedispatch accepting the job, which is slower than a
  // plain write, so this gets more than the default assertion budget.
  await expect(page).toHaveURL(/\/runs\/[0-9a-f-]{36}/, { timeout: 60_000 })

  // A live run opens on Logs. Overview is the section that stays quiet, which
  // keeps the status badge below the only thing on screen reading as a status.
  await page.getByRole("tab", { name: "Overview" }).click()

  // The routed page, not the whole shell. The app nests a <main> for the routed
  // outlet (components/shell/AppShell.tsx) inside the sidebar's own
  // (components/ui/sidebar.tsx), and the inner one is the run's page.
  const runPage = page.getByRole("main").last()
  const status = runPage.getByText(RUN_STATUS)

  await expect(status).toBeVisible()

  // Polled rather than `toHaveText(..., { timeout: RUN_TIMEOUT_MS })`, which
  // would sit out the whole budget (twice, with the CI retry) for a run that
  // reached Failed in thirty seconds. The budget is unchanged for a run that is
  // merely slow.
  await expect
    .poll(
      async () => {
        // `.catch`: only a terminal label may abort the poll. A read that throws
        // (the badge detached mid-render, or the regex transiently matching two
        // nodes while React swaps it) means keep polling, as `toHaveText` would.
        const label = (await status.innerText().catch(() => "")).trim()
        if (TERMINAL_FAILURES.includes(label)) throw new Error(`the run ended ${label}, not Completed`)
        return label
      },
      { timeout: RUN_TIMEOUT_MS, intervals: [POLL_INTERVAL_MS] },
    )
    .toBe("Completed")
})
