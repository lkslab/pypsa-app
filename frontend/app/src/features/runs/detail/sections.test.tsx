/** Sections of the run page: the tab bar, section defaults, failure banner, and the state each switch keeps. */
import { screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { RUN_JOBS } from "@/test/query-harness"
import {
  RUN_ID,
  http,
  loaded,
  tabState,
  setup,
  installRunPageLifecycle,
} from "../RunPage.test.fixtures"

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

describe("RunPage sections", () => {
  it("shows the workflow name on Overview", async () => {
    setup({ runOverrides: { status: "COMPLETED" } })
    expect(await screen.findByText("pypsa-eur")).toBeInTheDocument()
  })

  it("shows a Bundle badge for a study run", async () => {
    setup({ runOverrides: { status: "COMPLETED", study_id: "s1" } })
    await loaded()
    expect(await screen.findByText("Bundle")).toBeInTheDocument()
  })

  it("shows no Bundle badge for a plain run", async () => {
    setup({ runOverrides: { status: "COMPLETED", study_id: null } })
    await loaded()
    expect(screen.queryByText("Bundle")).not.toBeInTheDocument()
  })

  it("renders the section tabs, Jobs after Overview, in order", async () => {
    setup()
    await loaded()
    const tabs = screen.getAllByRole("tab").map((t) => t.textContent)
    expect(tabs).toEqual([
      "Overview",
      "Inputs",
      "Compare",
      "Jobs",
      "Execution",
      "Outputs",
      "Config",
    ])
    expect(screen.queryByRole("tab", { name: /workflow/i })).not.toBeInTheDocument()
  })

  it("lands a live run on Execution", async () => {
    setup()
    await loaded()
    expect(screen.getByRole("tab", { name: /execution/i })).toHaveAttribute("aria-selected", "true")
  })

  it("lands a finished run on Overview", async () => {
    setup({ runOverrides: { status: "COMPLETED" } })
    await loaded()
    expect(screen.getByRole("tab", { name: /overview/i })).toHaveAttribute("aria-selected", "true")
  })

  it("honours a stored config section regardless of status", async () => {
    setup({ config: "run:\n  co2limit: 0", state: { section: "config" } })
    await loaded()
    expect(screen.getByRole("tab", { name: /config/i })).toHaveAttribute("aria-selected", "true")
    expect(await screen.findByTestId("config-file")).toBeInTheDocument()
  })

  it("falls back to the default section for a stale section the retired Workflow tab left behind", async () => {
    setup({ runOverrides: { status: "COMPLETED" }, state: { section: "workflow" } })
    await loaded()
    expect(screen.getByRole("tab", { name: /overview/i })).toHaveAttribute("aria-selected", "true")
    expect(screen.queryByRole("tab", { name: /workflow/i })).not.toBeInTheDocument()
  })

  it("names the rule, wildcards and message for a failed run with a failed_job, hiding the traceback behind a disclosure", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({
      runOverrides: {
        status: "FAILED",
        failed_job: {
          snakemake_job_id: 12,
          rule: "solve_network",
          wildcards: { network: "elec", clusters: "37" },
          error_message: "infeasible problem",
          traceback: "Traceback (most recent call last):\n  boom",
        },
      },
    })
    await loaded()

    expect(await screen.findByText("solve_network")).toBeInTheDocument()
    expect(screen.getByText(/network=elec/)).toBeInTheDocument()
    expect(screen.getByText(/clusters=37/)).toBeInTheDocument()
    expect(screen.getByText("infeasible problem")).toBeInTheDocument()
    // The traceback is present but not shown until the disclosure opens.
    expect(screen.queryByText(/Traceback \(most recent call last\)/)).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: /traceback/i }))
    expect(await screen.findByText(/Traceback \(most recent call last\)/)).toBeInTheDocument()
  })

  it("shows the run's error text for a failed run with only error set", async () => {
    setup({ runOverrides: { status: "FAILED", error: "workflow could not be parsed" } })
    await loaded()
    expect(await screen.findByText("workflow could not be parsed")).toBeInTheDocument()
  })

  it("falls back to the generic failure line when a failed run has neither error nor failed_job", async () => {
    setup({ runOverrides: { status: "FAILED" } })
    await loaded()
    expect(await screen.findByText(/failed without reporting a rule error/i)).toBeInTheDocument()
  })

  it("writes the section into the tab's state on a section click", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup()
    await loaded()
    await userEvent.click(screen.getByRole("tab", { name: /outputs/i }))
    expect(tabState()).toMatchObject({ section: "outputs" })
    expect(screen.getByRole("tab", { name: /outputs/i })).toHaveAttribute("aria-selected", "true")
  })

  it("keeps a picked job and an open panel across a switch to Outputs and back", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup() // a live run, defaulting to Execution
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
    await loaded()

    await userEvent.click(await screen.findByRole("button", { name: /^per_sample.*\(job 1\)/ }))
    expect(screen.getByRole("button", { name: "Close log" })).toBeInTheDocument()

    await userEvent.click(screen.getByRole("tab", { name: /outputs/i }))
    await userEvent.click(screen.getByRole("tab", { name: /execution/i }))

    expect(await screen.findByRole("button", { name: "Close log" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /^per_sample.*\(job 1\)/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    )
  })

  it("opens a field-free link to execution without a selection", async () => {
    setup({ runOverrides: { status: "COMPLETED" }, state: { section: "execution" } })
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
    await loaded()

    expect(await screen.findByRole("button", { name: /^per_sample.*\(job 1\)/ })).toHaveAttribute(
      "aria-pressed",
      "false",
    )
    expect(screen.queryByRole("button", { name: "Close log" })).not.toBeInTheDocument()
  })
})
