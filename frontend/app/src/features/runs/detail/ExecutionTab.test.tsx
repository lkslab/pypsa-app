import type { ReactNode } from "react"
import { render, screen, within } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { RUN, RUN_JOBS, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { TabProvider } from "@/stores/tab-providers"
import { useTabStore } from "@/stores/tabs"
import { ExecutionTab } from "./ExecutionTab"

let sseState = { lines: [] as string[], status: "done" as const, dropped: 0, reconnect: vi.fn() }

vi.mock("@/lib/api/sse", () => ({
  useEventSource: () => sseState,
}))

// A literal, so the harness's `route` can pattern-match it against `{run_id}`.
const RUN_ID = "j1"
const COMPLETED_RUN = { ...RUN, status: "COMPLETED" as const }
const TAB_KEY = `run:${RUN_ID}`

// RUN_JOBS: jobs 1 and 2 (per_sample) feed job 3 (write_output), which failed.
const CONSOLE = [
  "Building DAG of jobs...",
  "[Thu Jan  1 00:00:00 2026]",
  "rule per_sample:",
  "    jobid: 1",
  "Finished jobid: 1 (Rule: per_sample)",
  "[Thu Jan  1 00:00:01 2026]",
  "rule per_sample:",
  "    jobid: 2",
  "Finished jobid: 2 (Rule: per_sample)",
  "[Thu Jan  1 00:00:02 2026]",
  "Error in rule write_output:",
  "    jobid: 3",
  "Exiting because a job execution failed. Look below for error messages",
]

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
  sseState = { lines: CONSOLE, status: "done", dropped: 0, reconnect: vi.fn() }
  useTabStore.setState({
    activeProjectId: "p1",
    projects: {
      p1: {
        groups: [{ id: "g1", entries: [{ key: TAB_KEY, desc: { kind: "run", runId: RUN_ID }, state: {} }], activeKey: TAB_KEY }],
        focusedGroupId: "g1",
      },
    },
  })
})

/** The section keeps its pick and open log in the tab, so it renders in the live entry. */
function Live({ children }: { children: ReactNode }) {
  const entry = useTabStore((s) => s.projects.p1?.groups[0].entries.find((e) => e.key === TAB_KEY))
  if (!entry) return null
  return (
    <TabProvider groupId="g1" entry={entry} isFocused>
      {children}
    </TabProvider>
  )
}

const renderTab = () =>
  render(
    <Live>
      <ExecutionTab run={COMPLETED_RUN} />
    </Live>,
    { wrapper: wrapper(testQueryClient()) },
  )

describe("ExecutionTab", () => {
  it("opens on the timeline alone, one row per depth", async () => {
    renderTab()

    expect(await screen.findByRole("button", { name: "Show the log of 2 jobs · depth 0, per_sample" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Show the log of depth 1, write_output" })).toBeInTheDocument()
    expect(screen.queryByRole("region", { name: "Log" })).not.toBeInTheDocument()
  })

  it("opens a row's log filtered to its jobs, and closes it on the cross", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    renderTab()

    await userEvent.click(await screen.findByRole("button", { name: /depth 0, per_sample/ }))
    const log = screen.getByRole("region", { name: "Log" })
    expect(log).toHaveTextContent("2 jobs · depth 0 · per_sample")
    expect(log).toHaveTextContent(`· 8 of ${CONSOLE.length} lines`)
    expect(within(log).queryByText("Error in rule write_output:")).not.toBeInTheDocument()
    expect(within(log).getByRole("button", { name: "Copy these lines" })).toBeInTheDocument()
    // An anchor Base UI renders in a button's role.
    expect(within(log).getByRole("button", { name: "Download the full log" })).toHaveAttribute(
      "href",
      `/api/v1/runs/${RUN_ID}/logs?format=text`,
    )

    await userEvent.click(within(log).getByRole("button", { name: "Close log" }))
    expect(screen.queryByRole("region", { name: "Log" })).not.toBeInTheDocument()
  })

  it("opens one job's log from its bar and marks its row", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    renderTab()

    await screen.findByRole("button", { name: /depth 1, write_output/ })
    // Job 3 never started in the fixture, so it draws no bar; job 1's does.
    await userEvent.click(screen.getByRole("button", { name: /^per_sample · sample=a/ }))

    const log = screen.getByRole("region", { name: "Log" })
    expect(log).toHaveTextContent("per_sample · sample=a")
    expect(log).toHaveTextContent(`· 4 of ${CONSOLE.length} lines`)
    expect(screen.getByRole("button", { name: /^per_sample · sample=a/ })).toHaveAttribute("aria-pressed", "true")
  })

  it("shows the whole log for a run that reported no jobs", async () => {
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, { ...RUN_JOBS, jobs: [], rules: [] })
    renderTab()

    const log = await screen.findByRole("region", { name: "Log" })
    expect(log).toHaveTextContent(`${CONSOLE.length} of ${CONSOLE.length} lines`)
    expect(within(log).queryByRole("button", { name: "Close log" })).not.toBeInTheDocument()
  })
})
