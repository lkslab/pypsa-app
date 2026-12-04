import { useState } from "react"
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import {
  RUN,
  apiRequests,
  consoleJson,
  renderApp,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import type { RunJob, RunResponse } from "@/lib/api/types"
import { EXECUTION_SCRATCH, type ExecutionState } from "../scratch"
import { ExecutionTab } from "./ExecutionTab"

// The Sheet asks the viewport for its animations, which jsdom lacks.
Element.prototype.getAnimations ??= () => []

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
    job(1, { rule: "fetch", cache: "HIT", outputs: ["results/a.nc"] }),
    job(2, {
      rule: "build",
      wildcards: { year: "2030" },
      upstream: [1],
      log_path: "logs/b.log",
      shellcmd: "python build.py --year 2030",
      scheduler_job_id: "sched-77",
      threads: 4,
      max_rss_mb: 512,
      inputs: ["results/a.nc"],
      outputs: ["results/b.nc"],
    }),
    job(3, {
      rule: "solve",
      status: "FAILED",
      upstream: [2],
      error_message: "solver blew up",
      inputs: ["results/b.nc"],
      outputs: ["results/c.nc"],
    }),
  ],
  rules: [],
  rulegraph: null,
}

const CONSOLE = consoleJson([
  ["Job 1: fetch", 1],
  ["Job 2: build", 2],
  ["Finished jobid: 2", 2],
  "unrelated",
])

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  ScriptedEventSource.reset()
  vi.stubGlobal("EventSource", ScriptedEventSource)
})

function Harness({
  run,
  initial,
  initialJob = "",
}: {
  run: RunResponse
  initial?: Partial<ExecutionState>
  initialJob?: string
}) {
  const [job, setJob] = useState(initialJob)
  const [state, setState] = useState<ExecutionState>({
    ...EXECUTION_SCRATCH.initial,
    ...initial,
  })
  return (
    <ExecutionTab
      run={run}
      job={job}
      onJob={setJob}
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
    http.route(`/api/v1/projects/${RUN.project_id}/networks`, { data: [] }, 200)
    // Both inputs and the build output exist, the failed job's output was never written.
    http.route(
      `/api/v1/projects/${RUN.project_id}/workdir`,
      {
        path: "results",
        entries: ["a", "b"].map((n) => ({
          name: `${n}.nc`,
          path: `results/${n}.nc`,
          kind: "file",
          size: 2048,
          state: "present",
        })),
        stale: false,
      },
      200,
    )
  })

  it("opens a terminal run chart-only without requesting the log", async () => {
    renderApp(<Harness run={COMPLETED_RUN} />, { stub: http })
    await screen.findByRole("button", { name: /build year=2030 \(job 2\)/ })
    expect(screen.queryByRole("button", { name: "Close log" })).toBeNull()
    expect(logRequests()).toHaveLength(0)
  })

  it("opens the peek on a bar click, leaves the console alone and closes on a second click", async () => {
    renderApp(<Harness run={COMPLETED_RUN} />, { stub: http })
    const bar = await screen.findByRole("button", { name: /build year=2030 \(job 2\)/ })
    fireEvent.click(bar)
    expect(await screen.findByTestId("job-peek")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "Close log" })).toBeNull()
    expect(logRequests()).toHaveLength(0)
    fireEvent.click(bar)
    expect(screen.queryByTestId("job-peek")).toBeNull()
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
    renderApp(<Harness run={COMPLETED_RUN} initialJob="99" />, {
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
      ScriptedEventSource.instances[0]!.emitRaw(
        "message",
        JSON.stringify({ n: 1, text: "Job 1: fetch", job: 1, error: false }),
      )
      ScriptedEventSource.instances[0]!.emitRaw(
        "message",
        JSON.stringify({ n: 2, text: "hello", job: null, error: false }),
      )
    })
    expect(await screen.findByText("hello")).toBeTruthy()
    expect(screen.getByRole("button", { name: "Close log" })).toBeTruthy()
  })

  it("explains an empty live run", async () => {
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, { ...JOBS, jobs: [] })
    renderApp(<Harness run={RUNNING_RUN} />, { stub: http })
    expect(await screen.findByText("No jobs")).toBeInTheDocument()
    expect(screen.getByText("Jobs appear here as they start.")).toBeInTheDocument()
  })

  it("explains an empty terminal run", async () => {
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, { ...JOBS, jobs: [] })
    renderApp(<Harness run={COMPLETED_RUN} />, { stub: http })
    expect(await screen.findByText("No jobs")).toBeInTheDocument()
    expect(screen.getByText("This run recorded no jobs.")).toBeInTheDocument()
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

  describe("glance and peek", () => {
    const barOf = (name: RegExp) => screen.findByRole("button", { name })

    it("shows a row's aggregate on hovering its label", async () => {
      renderApp(<Harness run={COMPLETED_RUN} />, { stub: http })
      fireEvent.mouseEnter(await screen.findByRole("button", { name: /^build1$/ }))
      const card = await screen.findByTestId("row-hover-card")
      expect(card.textContent).toMatch(/Jobs\s*1/)
      expect(card.textContent).toMatch(/Cached\s*0/)
      expect(card.textContent).toMatch(/Failed\s*0/)
      expect(card.textContent).toMatch(/Wall max\s*1s/)
      expect(card.textContent).toMatch(/Peak memory\s*512/)
    })

    it("opens the peek with the head line and the input and output cards", async () => {
      renderApp(<Harness run={COMPLETED_RUN} />, { stub: http })
      fireEvent.click(await barOf(/build year=2030 \(job 2\)/))
      const peek = await screen.findByTestId("job-peek")
      expect(peek.textContent).toContain("build")
      expect(peek.textContent).toContain("year=2030")
      expect(peek.textContent).toContain("4 threads")
      expect(peek.textContent).toContain("a.nc")
      expect(peek.textContent).toContain("b.nc")
      expect(peek.textContent).not.toContain("job 1")
      expect(screen.queryByRole("button", { name: /ask/i })).toBeNull()
    })

    it("sets the sheet to summary from Details", async () => {
      const onChange = vi.fn()
      renderApp(
        <ExecutionTab
          run={COMPLETED_RUN}
          job="2"
          onJob={() => {}}
          state={EXECUTION_SCRATCH.initial}
          onChange={onChange}
        />,
        { stub: http },
      )
      fireEvent.click(await screen.findByRole("button", { name: "Details" }))
      expect(onChange).toHaveBeenCalledWith({ sheet: "summary" })
    })

    it("shows the error and a not produced output for a failed job", async () => {
      renderApp(<Harness run={COMPLETED_RUN} initialJob="3" />, { stub: http })
      const peek = await screen.findByTestId("job-peek")
      expect(peek.textContent).toContain("solver blew up")
      await waitFor(() => expect(peek.textContent).toContain("not produced"))
    })

    it("renders no peek for a job id outside the payload", async () => {
      renderApp(<Harness run={COMPLETED_RUN} initialJob="99" />, { stub: http })
      await screen.findByRole("button", { name: /^fetch1$/ })
      expect(screen.queryByTestId("job-peek")).toBeNull()
    })

    it("hides rows outside the rule filter", async () => {
      renderApp(<Harness run={COMPLETED_RUN} initial={{ rules: ["fetch"] }} />, { stub: http })
      await screen.findByRole("button", { name: /^fetch1$/ })
      expect(screen.queryByRole("button", { name: /^build1$/ })).toBeNull()
      expect(screen.queryByRole("button", { name: /\(job 2\)/ })).toBeNull()
    })

    it("always draws cached bars hollow and Dim cached only fades them", async () => {
      renderApp(<Harness run={COMPLETED_RUN} />, { stub: http })
      const bar = await barOf(/fetch \(job 1\)/)
      expect(bar.className).toContain("bg-transparent")
      expect(bar.className).toContain("border-primary")
      expect(bar.className).not.toContain("opacity-40")
      fireEvent.click(screen.getByRole("switch", { name: "Dim cached" }))
      expect(bar.className).toContain("bg-transparent")
      expect(bar.className).toContain("opacity-40")
    })

    it("counts running, failed and cached jobs on the toolbar", async () => {
      renderApp(<Harness run={COMPLETED_RUN} />, { stub: http })
      await screen.findByRole("button", { name: /^fetch1$/ })
      expect(screen.getByText("1 failed")).toBeTruthy()
      expect(screen.getByText("1 cached")).toBeTruthy()
    })

    it("clears the job when the picked bar is clicked again", async () => {
      renderApp(<Harness run={COMPLETED_RUN} />, { stub: http })
      const bar = await barOf(/build year=2030 \(job 2\)/)
      fireEvent.click(bar)
      await screen.findByTestId("job-peek")
      fireEvent.click(bar)
      expect(screen.queryByTestId("job-peek")).toBeNull()
    })
  })

  describe("console panel and job sheet", () => {
    const consoleButton = () => screen.getByRole("button", { name: /^Console/ })

    it("defaults the console to open for a live run and closed for a terminal one", async () => {
      const live = renderApp(<Harness run={RUNNING_RUN} />, { stub: http })
      expect(await screen.findByRole("button", { name: "Close log" })).toBeTruthy()
      live.unmount()
      renderApp(<Harness run={COMPLETED_RUN} />, { stub: http })
      await screen.findByRole("button", { name: /^fetch1$/ })
      expect(screen.queryByRole("button", { name: "Close log" })).toBeNull()
    })

    it("lets an explicit state win over the run's liveness", async () => {
      renderApp(<Harness run={RUNNING_RUN} initial={{ console: "closed" }} />, { stub: http })
      await screen.findByRole("button", { name: /^Console/ })
      expect(screen.queryByRole("button", { name: "Close log" })).toBeNull()
    })

    it("toggles the console from its button without touching the picked job", async () => {
      renderApp(<Harness run={COMPLETED_RUN} initialJob="2" />, { stub: http })
      await screen.findByTestId("job-peek")
      expect(consoleButton().getAttribute("aria-pressed")).toBe("false")
      fireEvent.click(consoleButton())
      expect(await screen.findByText("4 of 4 lines")).toBeTruthy()
      expect(screen.getByTestId("job-peek")).toBeTruthy()
      fireEvent.click(consoleButton())
      expect(screen.queryByRole("button", { name: "Close log" })).toBeNull()
      expect(screen.getByTestId("job-peek")).toBeTruthy()
    })

    it("closing the console with its cross keeps the picked job", async () => {
      renderApp(<Harness run={COMPLETED_RUN} initialJob="2" initial={{ console: "open" }} />, {
        stub: http,
      })
      fireEvent.click(await screen.findByRole("button", { name: "Close log" }))
      expect(screen.queryByRole("button", { name: "Close log" })).toBeNull()
      expect(screen.getByTestId("job-peek")).toBeTruthy()
    })

    it("marks the picked job's lines in the gutter while showing the whole console", async () => {
      renderApp(<Harness run={COMPLETED_RUN} initialJob="2" initial={{ console: "open" }} />, {
        stub: http,
      })
      expect(await screen.findByText("4 of 4 lines")).toBeTruthy()
      const marked = [...document.querySelectorAll("[data-line][data-picked]")].map(
        (el) => el.textContent,
      )
      expect(marked).toEqual(["Job 2: build", "Finished jobid: 2"])
    })

    it("keeps the picked row when the rule filter hides it", async () => {
      renderApp(
        <Harness run={COMPLETED_RUN} initial={{ row: "0", console: "open", rules: ["build"] }} />,
        { stub: http },
      )
      await screen.findByRole("button", { name: /^build1$/ })
      expect(screen.queryByRole("button", { name: /^fetch1$/ })).toBeNull()
      expect(await screen.findByText("1 of 4 lines")).toBeTruthy()
    })

    it("shows the line count on the button while a live console is closed", async () => {
      renderApp(<Harness run={RUNNING_RUN} initial={{ console: "closed" }} />, { stub: http })
      await waitFor(() => expect(ScriptedEventSource.instances).toHaveLength(1))
      await act(async () => {
        await Promise.resolve()
        ScriptedEventSource.instances[0]!.emitRaw(
          "message",
          JSON.stringify({ n: 1, text: "x", job: null, error: false }),
        )
      })
      expect(await screen.findByRole("button", { name: "Console · 1 line" })).toBeTruthy()
    })

    it("gives the peek a solid backdrop", async () => {
      renderApp(<Harness run={COMPLETED_RUN} initialJob="2" />, { stub: http })
      const peek = await screen.findByTestId("job-peek")
      expect(peek.parentElement!.className).toContain("bg-background")
    })

    it("opens the sheet on Summary from Details with the drawer's fields", async () => {
      renderApp(<Harness run={COMPLETED_RUN} initialJob="2" />, { stub: http })
      fireEvent.click(await screen.findByRole("button", { name: "Details" }))
      const dialog = await screen.findByRole("dialog")
      expect(within(dialog).getByRole("tab", { name: "Summary", selected: true })).toBeTruthy()
      expect(within(dialog).getByText("Scheduler job").nextElementSibling?.textContent).toBe(
        "sched-77",
      )
      expect(within(dialog).getByText("Threads").nextElementSibling?.textContent).toBe("4")
      expect(within(dialog).getByText("#2")).toBeTruthy()
    })

    it("shows only the job's lines and the log link on the Log tab", async () => {
      renderApp(<Harness run={COMPLETED_RUN} initialJob="2" initial={{ sheet: "log" }} />, {
        stub: http,
      })
      const dialog = await screen.findByRole("dialog")
      expect(await within(dialog).findByText("Finished jobid: 2")).toBeTruthy()
      expect(within(dialog).queryByText("Job 1: fetch")).toBeNull()
      expect(within(dialog).queryByText("unrelated")).toBeNull()
      expect(
        within(dialog)
          .getByRole("link", { name: /open job log/i })
          .getAttribute("href"),
      ).toContain("logs/b.log")
    })

    it("shows the shell command on the Command tab", async () => {
      renderApp(<Harness run={COMPLETED_RUN} initialJob="2" initial={{ sheet: "command" }} />, {
        stub: http,
      })
      const dialog = await screen.findByRole("dialog")
      expect(within(dialog).getByText("python build.py --year 2030")).toBeTruthy()
    })

    it("shows the cards two-up on the Data tab and switches tabs through the state", async () => {
      renderApp(<Harness run={COMPLETED_RUN} initialJob="2" initial={{ sheet: "summary" }} />, {
        stub: http,
      })
      const dialog = await screen.findByRole("dialog")
      fireEvent.click(within(dialog).getByRole("tab", { name: "Data" }))
      expect(await within(dialog).findByText("a.nc")).toBeTruthy()
      expect(within(dialog).getByText("b.nc")).toBeTruthy()
    })

    it("closes the sheet without clearing the job", async () => {
      renderApp(<Harness run={COMPLETED_RUN} initialJob="2" initial={{ sheet: "summary" }} />, {
        stub: http,
      })
      const dialog = await screen.findByRole("dialog")
      fireEvent.click(within(dialog).getByRole("button", { name: "Close" }))
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
      expect(screen.getByTestId("job-peek")).toBeTruthy()
    })
  })
})
