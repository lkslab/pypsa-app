import { useState } from "react"
import { act, fireEvent, screen, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { RUN, apiRequests, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import type { RunJob, RunResponse } from "@/lib/api/types"
import { EXECUTION_SCRATCH, type ExecutionState } from "../scratch"
import { ExecutionTab } from "./ExecutionTab"

const RUN_ID = "j1"
const COMPLETED_RUN: RunResponse = { ...RUN, id: RUN_ID, status: "COMPLETED" }
const RUNNING_RUN: RunResponse = { ...RUN, id: RUN_ID, status: "RUNNING" }

const job = (id: number, extra: Partial<RunJob>): RunJob => ({
  snakemake_job_id: id,
  rule: `rule${id}`,
  status: "COMPLETED",
  wildcards: null,
  started_at: `2026-01-01T00:00:0${id}Z`,
  finished_at: `2026-01-01T00:00:0${id + 1}Z`,
  cache: null,
  reason: null,
  ...extra,
})

const JOBS = {
  jobs: [
    job(1, { rule: "fetch" }),
    job(2, {
      rule: "build",
      wildcards: { year: "2030" },
      upstream: [1],
      log_path: "logs/b.log",
    }),
    job(3, { rule: "solve", status: "FAILED", upstream: [2] }),
  ],
  rules: [],
  rulegraph: null,
}

const CONSOLE = ["Job 1: fetch", "Job 2: build", "Finished jobid: 2", "unrelated"].join("\n")

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  ScriptedEventSource.reset()
  vi.stubGlobal("EventSource", ScriptedEventSource)
})

function Harness({ run, initial }: { run: RunResponse; initial?: Partial<ExecutionState> }) {
  const [state, setState] = useState<ExecutionState>({
    ...EXECUTION_SCRATCH.initial,
    ...initial,
  })
  return (
    <ExecutionTab
      run={run}
      state={state}
      onChange={(patch) => setState((s) => ({ ...s, ...patch }))}
    />
  )
}

const logRequests = () => apiRequests(http).filter((r) => r.url.includes(`/runs/${RUN_ID}/logs`))

describe("ExecutionTab", () => {
  beforeEach(() => {
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, JOBS)
    http.route(`/api/v1/runs/${RUN_ID}/logs`, CONSOLE)
  })

  it("opens a terminal run chart-only without requesting the log", async () => {
    renderApp(<Harness run={COMPLETED_RUN} />, { stub: http })
    await screen.findByRole("button", { name: /build year=2030 \(job 2\)/ })
    expect(screen.queryByRole("button", { name: "Close log" })).toBeNull()
    expect(logRequests()).toHaveLength(0)
  })

  it("opens the job scope on a bar click and closes on a second click", async () => {
    renderApp(<Harness run={COMPLETED_RUN} />, { stub: http })
    const bar = await screen.findByRole("button", {
      name: /build year=2030 \(job 2\)/,
    })
    fireEvent.click(bar)
    expect(await screen.findByText("build · year=2030")).toBeTruthy()
    expect(await screen.findByText("2 of 4 lines")).toBeTruthy()
    expect(screen.getByRole("link", { name: "Open job log" }).getAttribute("href")).toContain(
      "logs/b.log",
    )
    fireEvent.click(bar)
    expect(screen.queryByRole("button", { name: "Close log" })).toBeNull()
  })

  it("opens the row scope on a row label click and presses it", async () => {
    renderApp(<Harness run={COMPLETED_RUN} />, { stub: http })
    const label = await screen.findByRole("button", { name: /^fetch1$/ })
    fireEvent.click(label)
    expect(await screen.findByText("1 of 4 lines")).toBeTruthy()
    expect(screen.getAllByText("fetch").length).toBeGreaterThan(1)
    expect(label.getAttribute("aria-pressed")).toBe("true")
  })

  it("opens the console unscoped and closes with the cross", async () => {
    renderApp(<Harness run={COMPLETED_RUN} />, { stub: http })
    await screen.findByRole("button", { name: /^fetch1$/ })
    fireEvent.click(screen.getByRole("button", { name: /Console/ }))
    expect(await screen.findByText("4 of 4 lines")).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "Close log" }))
    expect(screen.queryByRole("button", { name: "Close log" })).toBeNull()
  })

  it("closes a stored selection that is not in the payload", async () => {
    renderApp(<Harness run={COMPLETED_RUN} initial={{ panel: "job", job: "99" }} />, {
      stub: http,
    })
    await screen.findByRole("button", { name: /^fetch1$/ })
    await waitFor(() => expect(screen.queryByRole("button", { name: "Close log" })).toBeNull())
  })

  it("opens a live run with the console following the stream", async () => {
    renderApp(<Harness run={RUNNING_RUN} />, { stub: http })
    await waitFor(() => expect(ScriptedEventSource.instances).toHaveLength(1))
    await act(async () => {
      await Promise.resolve()
      ScriptedEventSource.instances[0]!.emitRaw("message", "Job 1: fetch\nhello")
    })
    expect(await screen.findByText("hello")).toBeTruthy()
    expect(screen.getByRole("button", { name: "Close log" })).toBeTruthy()
  })

  it("draws every job on row 0 when the payload has no upstream", async () => {
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, {
      ...JOBS,
      jobs: JOBS.jobs.map(({ upstream: _u, ...rest }) => rest),
    })
    renderApp(<Harness run={COMPLETED_RUN} />, { stub: http })
    await screen.findByRole("button", { name: /build year=2030 \(job 2\)/ })
    // Row labels are the buttons without spaces in their name ("rule" + count).
    const labels = screen.getAllByRole("button", { name: /^[a-z_]+\d+$/ })
    expect(labels).toHaveLength(1)
    expect(labels[0]!.textContent).toMatch(/3$/)
  })
})
