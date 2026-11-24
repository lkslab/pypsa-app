/**
 * useRunConsole: a terminal run reads the whole text log, a live run reads the
 * stream with line numbers continuing past dropped lines.
 */
import { act, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { RUN, renderAppHook, stubFetch, type FetchStub } from "@/test/query-harness"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import { useRunConsole } from "./use-run-console"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  ScriptedEventSource.reset()
  vi.stubGlobal("EventSource", ScriptedEventSource)
})

describe("useRunConsole", () => {
  it("tags the whole text log of a terminal run and is not live", async () => {
    http.route("/api/v1/runs/r1/logs", "a\nError in rule x:\nb")
    const { result } = renderAppHook(
      () => useRunConsole({ ...RUN, id: "r1", status: "COMPLETED" }, true),
      { stub: http },
    )
    await waitFor(() => expect(result.current.status).toBe("done"))
    expect(result.current.live).toBe(false)
    expect(result.current.lines.map((l) => [l.n, l.text])).toEqual([
      [1, "a"],
      [2, "Error in rule x:"],
      [3, "b"],
    ])
  })

  it("drops one trailing newline instead of counting an empty last line", async () => {
    http.route("/api/v1/runs/r1/logs", "a\nb\n")
    const { result } = renderAppHook(
      () => useRunConsole({ ...RUN, id: "r1", status: "COMPLETED" }, true),
      { stub: http },
    )
    await waitFor(() => expect(result.current.status).toBe("done"))
    expect(result.current.lines.map((l) => l.text)).toEqual(["a", "b"])
  })

  it("continues line numbers past the lines the stream dropped", async () => {
    const { result } = renderAppHook(
      () => useRunConsole({ ...RUN, id: "r1", status: "RUNNING" }, true),
      { stub: http },
    )
    const source = ScriptedEventSource.instances.at(-1)!
    act(() => {
      source.open()
      for (let i = 0; i < 51; i++) {
        source.emitRaw("message", Array.from({ length: 100 }, (_, j) => `l${i}-${j}`).join("\n"))
      }
    })
    await waitFor(() => expect(result.current.dropped).toBe(100))
    expect(result.current.lines[0]!.n).toBe(101)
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
