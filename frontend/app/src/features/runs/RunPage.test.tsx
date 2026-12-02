/**
 * RunPage decides what a viewer is allowed to do with someone else's run, and
 * the server will refuse anything it gets wrong. The branches that matter
 * (runs switched off, a run you do not own, a run that has already finished)
 * are invisible to tsc, so they are rendered here. RunPage reads its run id and
 * section off its tab, so the harness mounts it inside a live tab.
 */
import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { useState } from "react"
import { useTabStore } from "@/workspace"
import { describe, expect, it, vi } from "vitest"
import { DeleteRunConfirm } from "./confirms"
import { useActiveSessions } from "@/features/assistant"
import { RUN_JOBS, consoleJson, renderApp } from "@/test/query-harness"
import {
  RUN_ID,
  PROJECT_ID,
  run,
  http,
  loaded,
  scratchState,
  tabState,
  runTabOpen,
  setup,
  installRunPageLifecycle,
} from "./RunPage.test.fixtures"

// @pierre/diffs highlights via Shiki and virtualizes, neither of which jsdom can
// run, so stand-ins echo the props the config tab wires up.
vi.mock("@pierre/diffs/react", () => ({
  File: ({ file }: { file: { name: string; contents: string } }) => (
    <div data-testid="config-file" data-name={file.name}>
      {file.contents}
    </div>
  ),
  FileDiff: ({ fileDiff }: { fileDiff: { name?: string; prevName?: string } }) => (
    <div data-testid="config-diff">
      <span data-testid="diff-old">{fileDiff.prevName}</span>
      <span data-testid="diff-new">{fileDiff.name}</span>
    </div>
  ),
}))

installRunPageLifecycle()

// The Sheet asks the viewport for its animations, which jsdom lacks.
Element.prototype.getAnimations ??= () => []

describe("RunPage", () => {
  it("shows a skeleton while auth is still loading", async () => {
    setup({ authPending: true })
    await waitFor(() => expect(document.querySelector('[data-slot="skeleton"]')).not.toBeNull())
    expect(screen.queryByText(/runs are not enabled/i)).not.toBeInTheDocument()
    expect(screen.queryByRole("tab")).not.toBeInTheDocument()
  })

  it("says so when the server has runs switched off", async () => {
    setup({ runsEnabled: false })
    expect(await screen.findByText(/runs are not enabled/i)).toBeInTheDocument()
    // And asks for nothing about the run it will not show.
    expect(http.requests.some((r) => r.path.includes(RUN_ID))).toBe(false)
  })

  it("renders the boundary's error with the server's detail when the run read fails, and retry refetches", async () => {
    setup({ runFails: true })
    expect(await screen.findByText(/database unavailable/i)).toBeInTheDocument()
    const reads = () => http.requests.filter((r) => r.path === `/api/v1/runs/${RUN_ID}`).length
    const before = reads()
    http.route(`/api/v1/runs/${RUN_ID}`, run({ status: "COMPLETED" }))
    await userEvent.click(screen.getByRole("button", { name: /try again/i }))
    await waitFor(() => expect(reads()).toBeGreaterThan(before))
    expect(await screen.findByText("pypsa-eur")).toBeInTheDocument()
  })

  it("lists Compare third and leaves the default section alone", async () => {
    setup({ runOverrides: { status: "COMPLETED" } })
    await loaded()
    const tabs = screen.getAllByRole("tab").map((t) => t.textContent)
    expect(tabs.slice(0, 3)).toEqual(["Overview", "Inputs", "Compare"])
    expect(screen.getByRole("tab", { name: /overview/i })).toHaveAttribute("aria-selected", "true")
  })

  it("opens the Compare section when its tab is clicked", async () => {
    setup({ runOverrides: { status: "COMPLETED" } })
    await loaded()
    await userEvent.click(screen.getByRole("tab", { name: /compare/i }))
    await waitFor(() => expect(tabState()).toMatchObject({ section: "compare" }))
    expect(screen.getByRole("tab", { name: /compare/i })).toHaveAttribute("aria-selected", "true")
  })

  it("shows the run once it loads", async () => {
    setup({ runOverrides: { status: "COMPLETED" } })
    expect(await screen.findByText("pypsa-eur")).toBeInTheDocument()
    expect(screen.getByText(/cluster/)).toBeInTheDocument()
  })

  it("shows the Overview metadata line with sha, backend, configfile and the project role", async () => {
    setup({
      runOverrides: { status: "COMPLETED", configfile: "config/test/config.validator.yaml" },
    })
    await loaded()
    expect(await screen.findByText("abcdef12")).toBeInTheDocument()
    expect(screen.getByText("cluster")).toBeInTheDocument()
    expect(screen.getByText("config/test/config.validator.yaml")).toBeInTheDocument()
    // The project fetch behind the role line resolves after the run itself.
    expect(await screen.findByText("Editor via Nordics")).toBeInTheDocument()
  })

  it("labels the Jobs tile with done/total and the percent as its context line", async () => {
    setup({ runOverrides: { status: "COMPLETED", jobs_finished: 1, total_job_count: 4 } })
    await loaded()
    expect(await screen.findByText("1/4")).toBeInTheDocument()
    expect(screen.getByText("25%")).toBeInTheDocument()
  })

  it("shows exit 1 on Overview for a nonzero exit code", async () => {
    setup({ runOverrides: { status: "COMPLETED", exit_code: 1 } })
    await loaded()
    expect(await screen.findByText("exit 1")).toBeInTheDocument()
  })

  it("shows the no-telemetry badge on Overview when telemetry_missing is true", async () => {
    setup({ runOverrides: { status: "COMPLETED", telemetry_missing: true } })
    await loaded()
    expect(await screen.findByText("no telemetry")).toBeInTheDocument()
  })

  it.each([false, null])(
    "hides the no-telemetry badge when telemetry_missing is %s",
    async (value) => {
      setup({ runOverrides: { status: "COMPLETED", telemetry_missing: value } })
      await loaded()
      expect(screen.queryByText("no telemetry")).not.toBeInTheDocument()
    },
  )

  it("shows no exit code badge for a zero or missing exit code", async () => {
    setup({ runOverrides: { status: "COMPLETED", exit_code: 0 } })
    await loaded()
    expect(screen.queryByText(/^exit /)).not.toBeInTheDocument()
  })

  it("lists skipped paths on the overview when a collect skipped some", async () => {
    setup({
      runOverrides: {
        status: "COMPLETED",
        skipped_paths: ["results/base.nc", "logs/solve.log"],
      },
    })
    await loaded()
    expect(screen.getByRole("tab", { name: /overview/i })).toHaveAttribute("aria-selected", "true")
    expect(await screen.findByText("Kept the project's newer copy")).toBeInTheDocument()
    expect(screen.getByText("results/base.nc")).toBeInTheDocument()
    expect(screen.getByText("logs/solve.log")).toBeInTheDocument()
  })

  it("hides the skipped-paths block when nothing was skipped", async () => {
    setup({ runOverrides: { status: "COMPLETED", skipped_paths: [] } })
    await loaded()
    expect(screen.queryByText("Kept the project's newer copy")).not.toBeInTheDocument()
  })

  it("shows the Jobs, Peak memory and CPU time tiles from RUN_JOBS", async () => {
    setup({
      runOverrides: {
        status: "FAILED",
        jobs_finished: 2,
        total_job_count: 3,
        failed_job: {
          snakemake_job_id: 3,
          rule: "write_output",
          error_message: "fixture workflow: failing on purpose",
          traceback: "Traceback (most recent call last):\n  ...\nRuntimeError: failing on purpose",
          log_path: "logs/write_output.log",
        },
      },
    })
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
    await loaded()

    expect(await screen.findByText("2/3")).toBeInTheDocument()
    expect(screen.getByText("1 failed")).toBeInTheDocument()
    expect(screen.getByText("42.0 MB")).toBeInTheDocument()
    expect(screen.getByText("per_sample")).toBeInTheDocument()
  })

  it("shows the failure block's rule, job context and folded traceback from RUN_JOBS", async () => {
    setup({
      runOverrides: {
        status: "FAILED",
        total_job_count: 3,
        failed_job: {
          snakemake_job_id: 3,
          rule: "write_output",
          error_message: "fixture workflow: failing on purpose",
          traceback: "Traceback (most recent call last):\n  ...\nRuntimeError: failing on purpose",
          log_path: "logs/write_output.log",
        },
      },
    })
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
    await loaded()

    expect(await screen.findByText("write_output")).toBeInTheDocument()
    expect(screen.getByText(/job 3 of 3/)).toBeInTheDocument()
    const trigger = screen.getByRole("button", { name: /show traceback \(3 lines\)/i })
    expect(screen.queryByText(/Traceback \(most recent call last\)/)).not.toBeInTheDocument()
    const { default: userEvent } = await import("@testing-library/user-event")
    await userEvent.click(trigger)
    expect(await screen.findByText(/Traceback \(most recent call last\)/)).toBeInTheDocument()
  })

  it("shows – and no benchmarks for a run without benchmark data", async () => {
    setup({
      runOverrides: {
        status: "FAILED",
        failed_job: {
          snakemake_job_id: 3,
          rule: "write_output",
          error_message: "boom",
        },
      },
    })
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, {
      ...RUN_JOBS,
      rules: RUN_JOBS.rules.map((r) => ({ ...r, peak_rss_mb: null })),
    })
    await loaded()

    expect(await screen.findByText("no benchmarks")).toBeInTheDocument()
    expect(screen.getAllByText("–").length).toBeGreaterThan(0)
  })

  it("selects Execution with the job in the URL on Show job", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({
      runOverrides: {
        status: "FAILED",
        failed_job: {
          snakemake_job_id: 3,
          rule: "write_output",
          error_message: "boom",
        },
      },
    })
    // Job 3 must be in the payload, or the page clears the field under test.
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
    http.route(`/api/v1/runs/${RUN_ID}/logs`, consoleJson(["line one"]))
    await loaded()
    await userEvent.click(await screen.findByRole("button", { name: /show job/i }))

    expect(await screen.findByTestId("job-peek")).toBeInTheDocument()
    expect(tabState()).toMatchObject({ section: "execution", job: "3" })
    expect(screen.queryByRole("tab", { name: /^jobs$/i })).toBeNull()
  })

  it("lands on Execution from the failure banner's View logs", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({ runOverrides: { status: "FAILED", error: "workflow could not be parsed" } })
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
    http.route(`/api/v1/runs/${RUN_ID}/logs`, consoleJson(["line one"]))
    await loaded()
    await userEvent.click(await screen.findByRole("button", { name: /view logs/i }))

    expect(screen.getByRole("tab", { name: /execution/i })).toHaveAttribute("aria-selected", "true")
    expect(tabState()).toMatchObject({ section: "execution" })
  })

  it("opens the failed job's log from the banner's View logs", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({
      runOverrides: {
        status: "FAILED",
        failed_job: {
          snakemake_job_id: 3,
          rule: "write_output",
          error_message: "fixture workflow: failing on purpose",
          traceback: "Traceback (most recent call last):\n  ...\nRuntimeError: failing on purpose",
          log_path: "logs/write_output.log",
        },
      },
    })
    // The fixture's failed job has no start time, so it draws no bar; give it one.
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, {
      ...RUN_JOBS,
      jobs: RUN_JOBS.jobs.map((j) =>
        j.snakemake_job_id === 3 ? { ...j, started_at: "2026-01-01T00:00:02Z" } : j,
      ),
    })
    http.route(`/api/v1/runs/${RUN_ID}/logs`, consoleJson(["line one", "line two"]))
    await loaded()
    await userEvent.click(await screen.findByRole("button", { name: /view logs/i }))

    const dialog = await screen.findByRole("dialog")
    expect(within(dialog).getByRole("tab", { name: "Log", selected: true })).toBeInTheDocument()
    expect(within(dialog).getByRole("link", { name: /open job log/i })).toBeInTheDocument()
    expect(
      await screen.findByRole("button", { name: /^write_output.*\(job 3\)/, hidden: true }),
    ).toHaveAttribute("aria-pressed", "true")
    expect(tabState()).toMatchObject({ section: "execution", job: "3" })
    expect(scratchState()).toMatchObject({ execution: { sheet: "log" } })
  })

  it("opens the whole-run console from View logs when no job failed", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({ runOverrides: { status: "FAILED", error: "workflow could not be parsed" } })
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
    http.route(`/api/v1/runs/${RUN_ID}/logs`, consoleJson(["line one", "line two"]))
    await loaded()
    await userEvent.click(await screen.findByRole("button", { name: /view logs/i }))

    expect(await screen.findByRole("button", { name: "Close log" })).toBeInTheDocument()
    expect(screen.getByText("Console")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /^per_sample.*\(job 1\)/ })).toHaveAttribute(
      "aria-pressed",
      "false",
    )
    // An empty field is dropped from the stored state.
    expect(tabState()).toMatchObject({ section: "execution" })
    expect(tabState().job ?? "").toBe("")
  })

  it("reopens the dispatching chat on the session that owns it, without navigating away", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({ runOverrides: { status: "COMPLETED", agent_session_id: "sess-1" } })

    await userEvent.click(await screen.findByRole("button", { name: /dispatched from chat/i }))

    expect(useActiveSessions.getState().activeSessions[PROJECT_ID]).toBe("sess-1")
    expect(useTabStore.getState().frame.chat).toBe(true)
    // Still on the run's own tab, nothing to navigate away to.
    expect(await screen.findByText("pypsa-eur")).toBeInTheDocument()
  })

  it("shows no chat link on Overview for a run without a session", async () => {
    setup({ runOverrides: { status: "COMPLETED" } })
    await loaded()
    expect(screen.queryByRole("button", { name: /dispatched from chat/i })).not.toBeInTheDocument()
  })

  it.each([
    ["owner", "RUNNING"],
    ["owner", "COMPLETED"],
    ["editor", "RUNNING"],
    ["editor", "COMPLETED"],
    ["viewer", "RUNNING"],
    ["viewer", "COMPLETED"],
  ] as const)(
    "offers no Cancel or More actions button, whatever the role or the run's status (%s, %s)",
    async (effective_role, status) => {
      const { default: userEvent } = await import("@testing-library/user-event")
      setup({ runOverrides: { effective_role, status } })
      await screen.findByRole("tab", { name: /overview/i })
      expect(screen.queryByRole("button", { name: /cancel/i })).not.toBeInTheDocument()
      expect(screen.queryByRole("button", { name: /more actions/i })).not.toBeInTheDocument()

      await userEvent.click(screen.getByRole("tab", { name: /overview/i }))
      expect(screen.queryByRole("button", { name: /cancel/i })).not.toBeInTheDocument()
      expect(screen.queryByRole("button", { name: /more actions/i })).not.toBeInTheDocument()
    },
  )

  it("shows no status badge or role line outside Overview", async () => {
    setup() // a live run, defaulting to Execution
    await loaded()
    expect(screen.getByRole("tab", { name: /execution/i })).toHaveAttribute("aria-selected", "true")
    expect(screen.queryByText("Running")).not.toBeInTheDocument()
    expect(screen.queryByText(/^Editor via /)).not.toBeInTheDocument()
  })

  it("closes its tab after deleting the run being viewed", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    const client = setup({ runOverrides: { status: "COMPLETED" } })
    await loaded()

    // The confirm shares the page's query client, as in the real app.
    function ConfirmHarness() {
      const [open, setOpen] = useState(true)
      if (!open) return null
      return (
        <DeleteRunConfirm
          request={{ kind: "delete-run", id: RUN_ID, label: "pypsa-eur" }}
          onOpenChange={setOpen}
        />
      )
    }
    renderApp(<ConfirmHarness />, { stub: http, client })

    http.reply({ message: "deleted" }, 200) // consumed by the DELETE call
    // Consumed by the refetch the delete's cache reset triggers, the run is truly gone now.
    http.route(`/api/v1/runs/${RUN_ID}`, { detail: "Run not found" }, 404)

    await userEvent.click(screen.getByRole("button", { name: "Delete run" }))

    await waitFor(() => expect(runTabOpen()).toBe(false))
    expect(screen.queryByText("pypsa-eur")).not.toBeInTheDocument()
  })

  it("renders no Output files card on the overview and never asks for an outputs list", async () => {
    setup({ runOverrides: { status: "COMPLETED" } })
    await loaded()
    expect(screen.getByRole("tab", { name: /overview/i })).toHaveAttribute("aria-selected", "true")
    expect(screen.queryByText("Output files")).not.toBeInTheDocument()
    expect(http.requests.some((r) => r.path === `/api/v1/runs/${RUN_ID}/outputs`)).toBe(false)
  })

  it("asks for compare candidates from this project only", async () => {
    setup({
      config: "run:\n  co2limit: 0",
      runOverrides: { status: "COMPLETED" },
      state: { section: "config" },
    })
    await loaded()
    await waitFor(() => {
      const list = http.requests.find((r) => r.path === "/api/v1/runs/")
      const filter = list && new URL(list.url).searchParams.get("filter_q")
      expect(filter).toContain('"project"')
      expect(filter).toContain(PROJECT_ID)
    })
  })
})
