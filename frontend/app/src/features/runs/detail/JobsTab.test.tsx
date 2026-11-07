import { useEffect, useState, type ReactNode } from "react"
import { act, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import {
  RUN,
  RUN_JOBS,
  apiRequests,
  renderApp,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import type { RunResponse } from "@/lib/api/types"
import { TabProvider } from "@/workspace"
import { useTabStore } from "@/workspace"
import { JobsTab } from "./JobsTab"

// ScrollArea/Sheet ask the viewport for its animations, which jsdom lacks.
Element.prototype.getAnimations ??= () => []

// A literal, not RUN.id (typed as plain `string`), so the harness's `route`
// can pattern-match it against the schema's `{run_id}` path template.
const RUN_ID = "j1"
const RUNNING_RUN = { ...RUN, status: "RUNNING" as const }
const COMPLETED_RUN = { ...RUN, status: "COMPLETED" as const }
const TAB_KEY = `run:${RUN_ID}`

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  useTabStore.setState({
    activeProjectId: "p1",
    projects: {
      p1: {
        groups: [
          {
            id: "g1",
            entries: [
              {
                key: TAB_KEY,
                desc: { kind: "run", runId: RUN_ID, projectId: "p1" },
                state: { fields: {}, scratch: {} },
              },
            ],
            activeKey: TAB_KEY,
          },
        ],
        focusedGroupId: "g1",
      },
    },
  })
})

afterEach(() => {
  vi.useRealTimers()
})

/** JobsTab keeps its filter and Dim cached switch in the tab, so it needs the
 * live entry (following the store, the way the real editor group does) rather
 * than a one-shot object, or a write would never be seen back. */
function Live({ children }: { children: ReactNode }) {
  const entry = useTabStore((s) => s.projects.p1?.groups[0].entries.find((e) => e.key === TAB_KEY))
  if (!entry) return null
  return (
    <TabProvider groupId="g1" entry={entry} isFocused>
      {children}
    </TabProvider>
  )
}

function renderTab(props: Partial<Parameters<typeof JobsTab>[0]> = {}) {
  return renderApp(
    <Live>
      <JobsTab run={COMPLETED_RUN} selectedJob="" onSelectJob={vi.fn()} {...props} />
    </Live>,
    { stub: http },
  )
}

/** A controlled JobsTab whose `selectedJob` actually moves on a click, the way
 * RunPage's query string does, so a click-then-assert test can see the drawer open. */
function ControlledTab({ run, initialJob = "" }: { run: RunResponse; initialJob?: string }) {
  const [selectedJob, onSelectJob] = useState(initialJob)
  return <JobsTab run={run} selectedJob={selectedJob} onSelectJob={onSelectJob} />
}

function renderControlled(run: RunResponse, initialJob = "") {
  return renderApp(
    <Live>
      <ControlledTab run={run} initialJob={initialJob} />
    </Live>,
    { stub: http },
  )
}

describe("JobsTab", () => {
  it("renders one row per rule with the Jobs, Wall max and Peak mem values from RUN_JOBS", async () => {
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
    renderTab()

    expect(await screen.findByText("per_sample")).toBeInTheDocument()
    expect(screen.getByText("write_output")).toBeInTheDocument()
    expect(screen.getByText("2/2")).toBeInTheDocument()
    expect(screen.getByText("0/1")).toBeInTheDocument()
    expect(screen.getByText("1s")).toBeInTheDocument()
    expect(screen.getByText("42.0 MB")).toBeInTheDocument()
  })

  it("draws the failed job's bar with the destructive class and shows the marker time", async () => {
    const jobs = {
      ...RUN_JOBS,
      jobs: RUN_JOBS.jobs.map((job) =>
        job.snakemake_job_id === 3 ? { ...job, started_at: "2026-01-01T00:00:02Z" } : job,
      ),
    }
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, jobs)
    renderTab()

    await screen.findByText("write_output")
    const bar = screen.getByRole("button", { name: /^write_output ·/ })
    expect(bar.className).toContain("bg-destructive")
    expect(screen.getByText(/^failed /)).toBeInTheDocument()
  })

  it("draws no failure marker for the completed fixture with no FAILED job", async () => {
    const jobs = {
      ...RUN_JOBS,
      jobs: RUN_JOBS.jobs.filter((job) => job.status !== "FAILED"),
      rules: RUN_JOBS.rules.map((rule) =>
        rule.rule === "write_output" ? { ...rule, failed: 0, completed: 1 } : rule,
      ),
    }
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, jobs)
    renderTab()

    await screen.findByText("per_sample")
    expect(screen.queryByText(/^failed /)).not.toBeInTheDocument()
  })

  it("filters lanes by rule name and by wildcard value", async () => {
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
    const { default: userEvent } = await import("@testing-library/user-event")
    renderTab()
    await screen.findByText("per_sample")

    const filter = screen.getByPlaceholderText("Filter rules")
    await userEvent.type(filter, "per_s")
    expect(screen.getByText("per_sample")).toBeInTheDocument()
    expect(screen.queryByText("write_output")).not.toBeInTheDocument()

    await userEvent.clear(filter)
    await userEvent.type(filter, "a")
    expect(screen.getByText("per_sample")).toBeInTheDocument()
  })

  it("clicking a bar opens the drawer with the rule title, wildcards and the log link", async () => {
    const jobs = {
      ...RUN_JOBS,
      jobs: RUN_JOBS.jobs.map((job) =>
        job.snakemake_job_id === 1 ? { ...job, log_path: "logs/per_sample_a.log" } : job,
      ),
    }
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, jobs)
    const { default: userEvent } = await import("@testing-library/user-event")
    renderControlled(COMPLETED_RUN)
    await screen.findByText("per_sample")

    const bar = screen.getByRole("button", { name: /sample=a/ })
    await userEvent.click(bar)

    expect(await screen.findByRole("heading", { name: "per_sample" })).toBeInTheDocument()
    expect(screen.getByText("sample=a")).toBeInTheDocument()
    expect(screen.getByRole("link", { name: /open log/i })).toHaveAttribute(
      "href",
      "/api/v1/runs/j1/outputs/logs/per_sample_a.log?format=text",
    )
  })

  it("clicking the write_output lane opens the drawer on its failed job with the error message", async () => {
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
    const { default: userEvent } = await import("@testing-library/user-event")
    renderControlled(COMPLETED_RUN)
    await screen.findByText("write_output")

    await userEvent.click(screen.getByRole("button", { name: "write_output" }))

    expect(await screen.findByRole("heading", { name: "write_output" })).toBeInTheDocument()
    expect(screen.getByText("fixture workflow: failing on purpose")).toBeInTheDocument()
  })

  it("opens the drawer on mount for a ?job= deep link", async () => {
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
    renderTab({ selectedJob: "3" })

    expect(await screen.findByRole("heading", { name: "write_output" })).toBeInTheDocument()
    expect(screen.getByText("fixture workflow: failing on purpose")).toBeInTheDocument()
  })

  it("polls while live, adds a bar from a second response, then refetches once on the live-to-terminal flip and stops", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
    // The run prop is swapped in place, so the providers around it stay mounted.
    let setRun!: (run: RunResponse) => void
    function Swappable() {
      const [run, set] = useState<RunResponse>(RUNNING_RUN)
      useEffect(() => {
        setRun = set
      }, [set])
      return <JobsTab run={run} selectedJob="" onSelectJob={vi.fn()} />
    }
    renderApp(
      <Live>
        <Swappable />
      </Live>,
      { stub: http },
    )

    await waitFor(() => expect(screen.getByText("per_sample")).toBeInTheDocument())
    expect(apiRequests(http)).toHaveLength(1)
    expect(screen.getAllByRole("button", { name: /^per_sample ·/ })).toHaveLength(2)

    const withThird = {
      ...RUN_JOBS,
      jobs: [
        ...RUN_JOBS.jobs,
        {
          snakemake_job_id: 4,
          rule: "per_sample",
          status: "RUNNING" as const,
          wildcards: { sample: "c" },
          started_at: "2026-01-01T00:00:02Z",
        },
      ],
    }
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, withThird)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    expect(apiRequests(http)).toHaveLength(2)
    await waitFor(() =>
      expect(screen.getAllByRole("button", { name: /^per_sample ·/ })).toHaveLength(3),
    )

    act(() => setRun({ ...RUNNING_RUN, status: "COMPLETED" }))
    await waitFor(() => expect(apiRequests(http)).toHaveLength(3))

    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    expect(apiRequests(http)).toHaveLength(3)
  })

  it("shows the empty state for a terminal run with an empty jobs array", async () => {
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, { jobs: [], rules: [], rulegraph: null })
    renderTab()

    expect(await screen.findByText("No job records for this run")).toBeInTheDocument()
    expect(screen.getByText(/Snakemake 8 or a run that never started/)).toBeInTheDocument()
  })

  it("shows a cached badge and the Dim cached switch, and the per_sample lane's cached count", async () => {
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
    renderTab()

    await screen.findByText("per_sample")
    // `1 cached` renders twice, in the header badge and the per_sample lane's
    // cell, so the assertions below pin both: one outside any table cell
    // (the header badge), one scoped into that lane's own <td>.
    expect(screen.getAllByText("1 cached")).toHaveLength(2)
    expect(screen.getAllByText("1 cached").find((el) => !el.closest("td"))).toBeDefined()
    expect(screen.getByRole("switch", { name: "Dim cached" })).toBeInTheDocument()
    expect(screen.getByText("2/2").closest("td")).toHaveTextContent("1 cached")
    expect(screen.getByText("Cached")).toBeInTheDocument()
  })

  it("hides the cached badge and switch when no rule has any cached job", async () => {
    const jobs = {
      ...RUN_JOBS,
      jobs: RUN_JOBS.jobs.map((job) => ({ ...job, cache: null, reason: null })),
      rules: RUN_JOBS.rules.map((rule) => ({ ...rule, cached: 0 })),
    }
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, jobs)
    renderTab()

    await screen.findByText("per_sample")
    expect(screen.queryByText(/cached$/)).not.toBeInTheDocument()
    expect(screen.queryByRole("switch", { name: "Dim cached" })).not.toBeInTheDocument()
  })

  it("draws the cache-hit job's bar hollow, marks its label, and dims it only once toggled", async () => {
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
    const { default: userEvent } = await import("@testing-library/user-event")
    renderTab()
    await screen.findByText("per_sample")

    const hitBar = screen.getByRole("button", { name: /sample=a.*cached$/ })
    const storedBar = screen.getByRole("button", { name: /sample=b/ })
    expect(hitBar.className).toContain("border-primary")
    expect(hitBar.className).not.toContain("opacity-30")
    expect(storedBar.className).not.toContain("opacity-30")

    await userEvent.click(screen.getByRole("switch", { name: "Dim cached" }))

    expect(hitBar.className).toContain("opacity-30")
    expect(storedBar.className).not.toContain("opacity-30")
  })
})
