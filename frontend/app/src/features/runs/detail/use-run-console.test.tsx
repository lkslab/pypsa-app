/**
 * useRunConsole: a terminal run reads the server-tagged json, a live run parses
 * the stream's tagged lines, and line numbers continue past dropped lines.
 */
import { act, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import {
  RUN,
  apiRequests,
  consoleJson,
  renderAppHook,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import { useRunConsole } from "./use-run-console"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  ScriptedEventSource.reset()
  vi.stubGlobal("EventSource", ScriptedEventSource)
})

const frame = (n: number, text: string, job: number | null = null, error = false) =>
  JSON.stringify({ n, text, job, error })

describe("useRunConsole", () => {
  it("keeps the server's tags for a terminal run and is not live", async () => {
    http.route(
      "/api/v1/runs/r1/logs",
      consoleJson(["a", ["Error in rule x:", 3, true], ["    jobid: 3", 3, true], "b"]),
    )
    const { result } = renderAppHook(
      () => useRunConsole({ ...RUN, id: "r1", status: "COMPLETED" }, true),
      { stub: http },
    )
    await waitFor(() => expect(result.current.status).toBe("done"))
    expect(result.current.live).toBe(false)
    expect(result.current.lines.map((l) => [l.n, l.text, l.job, l.error])).toEqual([
      [1, "a", null, false],
      [2, "Error in rule x:", 3, true],
      [3, "    jobid: 3", 3, true],
      [4, "b", null, false],
    ])
  })

  it("asks the endpoint for the json format", async () => {
    http.route("/api/v1/runs/r1/logs", consoleJson(["a"]))
    const { result } = renderAppHook(
      () => useRunConsole({ ...RUN, id: "r1", status: "COMPLETED" }, true),
      { stub: http },
    )
    await waitFor(() => expect(result.current.status).toBe("done"))
    expect(apiRequests(http).at(-1)?.url).toContain("format=json")
  })

  it("parses the stream's tagged lines", async () => {
    const { result } = renderAppHook(
      () => useRunConsole({ ...RUN, id: "r1", status: "RUNNING" }, true),
      { stub: http },
    )
    const source = ScriptedEventSource.instances.at(-1)!
    act(() => {
      source.open()
      source.emitRaw("message", frame(1, "Job 4: solve", 4))
      source.emitRaw("message", frame(2, "plain"))
    })
    await waitFor(() => expect(result.current.lines).toHaveLength(2))
    expect(result.current.live).toBe(true)
    expect(result.current.dropped).toBe(0)
    expect(result.current.lines.map((l) => [l.n, l.job])).toEqual([
      [1, 4],
      [2, null],
    ])
  })

  it("derives dropped from the first held line's number", async () => {
    const { result } = renderAppHook(
      () => useRunConsole({ ...RUN, id: "r1", status: "RUNNING" }, true),
      { stub: http },
    )
    const source = ScriptedEventSource.instances.at(-1)!
    act(() => {
      source.open()
      for (let i = 0; i < 5100; i++) source.emitRaw("message", frame(i + 1, `l${i}`))
    })
    await waitFor(() => expect(result.current.dropped).toBe(100))
    expect(result.current.lines[0]!.n).toBe(101)
  })

  it("drops frames replayed after a reconnect and skips malformed ones", async () => {
    const { result } = renderAppHook(
      () => useRunConsole({ ...RUN, id: "r1", status: "RUNNING" }, true),
      { stub: http },
    )
    const source = ScriptedEventSource.instances.at(-1)!
    act(() => {
      source.open()
      source.emitRaw("message", frame(1, "a"))
      source.emitRaw("message", frame(2, "b"))
      source.emitRaw("message", "not json")
      source.emitRaw("message", frame(1, "a"))
      source.emitRaw("message", frame(2, "b"))
      source.emitRaw("message", frame(3, "c"))
    })
    await waitFor(() => expect(result.current.lines).toHaveLength(3))
    expect(result.current.lines.map((l) => l.n)).toEqual([1, 2, 3])
  })

  it("opens no stream and no request while disabled", () => {
    const { result } = renderAppHook(
      () => useRunConsole({ ...RUN, id: "r1", status: "RUNNING" }, false),
      { stub: http },
    )
    expect(ScriptedEventSource.instances).toHaveLength(0)
    expect(result.current.live).toBe(true)
    expect(result.current.lines).toEqual([])
  })
})
