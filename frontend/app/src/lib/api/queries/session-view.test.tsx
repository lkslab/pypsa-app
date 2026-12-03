/** useSessionView, driven by a hand-scripted ScriptedEventSource. */
import { act, waitFor } from "@testing-library/react"
import type { QueryClient } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type {
  AgentMessageResponse,
  AgentSessionSummary,
  AgentSessionView,
  MonitorResponse,
  ProjectListResponse,
  ProjectResponse,
  Resource,
  WireFrame,
} from "@/lib/api/types"
import {
  apiRequests,
  recordInvalidations,
  renderAppHook,
  stubFetch,
  testQueryClient,
  type FetchStub,
} from "@/test/query-harness"
import { ScriptedEventSource, settledFrame } from "@/test/scripted-event-source"
import { RECONNECT_BASE_MS } from "../stream"
import { FLUSH_MS, useSessionView } from "./agent"
import { adminKeys } from "./admin"
import { agentKeys } from "./agent"
import { projectKeys } from "./projects"
import { reportKeys } from "./reports"
import { runKeys } from "./runs"

const SESSION = "s1"
const PROJECT = "p1"
const VIEW_PATH = `/api/v1/agent/sessions/${SESSION}`
const STREAM_PATH = `/api/v1/agent/sessions/${SESSION}/stream`

const row = (id: string, extra: Partial<AgentMessageResponse> = {}): AgentMessageResponse => ({
  id,
  role: "assistant",
  parts: { version: 1, parts: [] },
  parts_seq: "0",
  active: true,
  status: "streaming",
  created_at: "2026-01-01T00:00:00Z",
  ...extra,
})

/** The routed view: seq `0`, so every auto-assigned frame id is after it, and one live row `m1` with empty parts. */
const view = (extra: Partial<AgentSessionView> = {}): AgentSessionView => ({
  id: SESSION,
  project_id: PROJECT,
  name: "Session",
  model: "sonnet",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  seq: "0",
  skills: [],
  cost: { amount: 0, currency: "EUR", unpriced: [] },
  monitors: [],
  messages: [row("m1")],
  ...extra,
})

const monitor = (id: string): MonitorResponse => ({
  id,
  kind: "run",
  name: `run ${id}`,
  started_at: "2026-01-01T00:00:00Z",
  state: "armed",
  subject_id: `subject-${id}`,
})

const project = (): ProjectResponse => ({
  id: PROJECT,
  name: "Project",
  name_is_default: true,
  effective_role: "owner",
  instance_visible: false,
  path_missing: false,
  via_admin: false,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
})

const delta = (text: string, message_id = "m1"): WireFrame => ({
  event: "text-delta",
  message_id,
  delta: text,
})
const toolResult = (id: string, touched: Resource[] = [], message_id = "m1"): WireFrame => ({
  event: "tool-result",
  message_id,
  id,
  summary: "ok",
  touched,
})

const textOf = (data: AgentSessionView | undefined, id = "m1"): string =>
  (data?.messages?.find((m) => m.id === id)?.parts.parts ?? [])
    .map((p) => (p.type === "text" ? p.text : ""))
    .join("")

let http: FetchStub
let client: QueryClient

/** Caches a row no hook observes; the test client's `gcTime: 0` would otherwise collect it on the next tick. */
function seed(queryKey: readonly unknown[], data: unknown) {
  client.setQueryDefaults(queryKey, { gcTime: Infinity })
  client.setQueryData(queryKey, data)
}

const source = () => ScriptedEventSource.instances.at(-1)!
const viewGets = () =>
  http.requests.filter((r) => r.method === "GET" && r.path === VIEW_PATH).length

function mount(
  sessionId: string | undefined,
  projectId?: string,
  opts?: Parameters<typeof useSessionView>[2],
) {
  return renderAppHook(({ id }) => useSessionView(id, projectId, opts), {
    client,
    stub: http,
    initialProps: { id: sessionId },
  })
}

/** Mounted with the open's fetch landed, so later frames take the flush path rather than the buffer. */
async function mounted(
  sessionId: string | undefined = SESSION,
  projectId?: string,
  opts?: Parameters<typeof useSessionView>[2],
) {
  const hook = mount(sessionId, projectId, opts)
  await waitFor(() => {
    expect(viewGets()).toBe(2)
    expect(hook.result.current.isFetching).toBe(false)
    expect(hook.result.current.data).toBeDefined()
  })
  return hook
}

/**
 * Holds the stream's reconnect timer until `fire()` and runs every other timer for real,
 * as fake timers a timed-out test switched on leak into the next test.
 */
function holdReconnects() {
  const realSetTimeout = globalThis.setTimeout
  const realClearTimeout = globalThis.clearTimeout
  const held = new Map<unknown, () => void>()
  vi.spyOn(globalThis, "setTimeout").mockImplementation(((
    fn: (...args: unknown[]) => void,
    ms?: number,
    ...args: unknown[]
  ) => {
    if (ms !== RECONNECT_BASE_MS) return realSetTimeout(fn, ms, ...args)
    const handle = realSetTimeout(() => {}, 0)
    held.set(handle, () => fn(...args))
    return handle
  }) as typeof setTimeout)
  vi.spyOn(globalThis, "clearTimeout").mockImplementation((handle) => {
    held.delete(handle)
    realClearTimeout(handle)
  })
  return {
    get pending() {
      return held.size
    },
    fire() {
      const due = [...held.values()]
      held.clear()
      for (const run of due) run()
    },
  }
}

beforeEach(() => {
  http = stubFetch()
  http.route(VIEW_PATH, view())
  ScriptedEventSource.reset()
  vi.stubGlobal("EventSource", ScriptedEventSource)
  client = testQueryClient()
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  client.clear()
})

describe("useSessionView", () => {
  it("opens one stream per session id and closes it on id change and on unmount", async () => {
    http.route("/api/v1/agent/sessions/s2", view({ id: "s2" }))
    const { rerender, unmount } = mount(SESSION)
    await waitFor(() => expect(ScriptedEventSource.instances).toHaveLength(1))
    expect(source().url).toBe(STREAM_PATH)

    rerender({ id: "s2" })
    await waitFor(() => expect(ScriptedEventSource.instances).toHaveLength(2))
    expect(ScriptedEventSource.instances[0].closed).toBe(true)
    expect(source().url).toBe("/api/v1/agent/sessions/s2/stream")

    unmount()
    expect(source().closed).toBe(true)
  })

  it("opens nothing without a session id", async () => {
    mount(undefined)
    await act(async () => {})
    expect(ScriptedEventSource.instances).toHaveLength(0)
    expect(apiRequests(http)).toHaveLength(0)
  })

  it("fetches the view on open and applies the buffered frames after its seq", async () => {
    // Ids 1-0 and 2-0 are at or before the row's parts_seq, 3-0 is after it.
    http.route(VIEW_PATH, view({ seq: "2-0", messages: [row("m1", { parts_seq: "2-0" })] }))
    ScriptedEventSource.script = [delta("stale "), delta("also stale "), delta("live")]
    const { result } = mount(SESSION)
    await waitFor(() => expect(textOf(result.current.data)).toBe("live"))
    expect(result.current.data?.seq).toBe("3-0")
  })

  it("abandons a fetch that started before the open and applies the buffer to the later snapshot", async () => {
    const answers: ((body: AgentSessionView) => void)[] = []
    http.route(VIEW_PATH, () => new Promise<AgentSessionView>((resolve) => answers.push(resolve)))
    const { result } = mount(SESSION)
    // The mount fetch went out before the stream opened; the open abandons it and fetches again.
    await waitFor(() => expect(viewGets()).toBe(2))
    act(() => source().emit(delta("live"), "3-0"))

    answers[1](view({ name: "after open" }))
    await waitFor(() => expect(result.current.data?.name).toBe("after open"))
    expect(textOf(result.current.data)).toBe("live")

    answers[0](view({ name: "before open", seq: "9-0" }))
    await act(async () => {})
    expect(result.current.data?.name).toBe("after open")
    expect(result.current.data?.seq).toBe("3-0")
  })

  it("aborts the abandoned mount fetch at the transport and leaves the open's own fetch live", async () => {
    const signals: AbortSignal[] = []
    const inner = globalThis.fetch
    vi.stubGlobal("fetch", (input: Request | string, init?: RequestInit) => {
      const request = typeof input === "string" ? new Request(input, init) : input
      if (new URL(request.url).pathname === VIEW_PATH) signals.push(request.signal)
      return inner(input, init)
    })
    http.route(VIEW_PATH, () => new Promise<AgentSessionView>(() => {}))
    mount(SESSION)
    await waitFor(() => expect(signals).toHaveLength(2))
    expect(signals[0].aborted).toBe(true)
    expect(signals[1].aborted).toBe(false)
  })

  it("holds an earlier open's buffer until a second open's own snapshot lands", async () => {
    const answers: ((body: AgentSessionView) => void)[] = []
    http.route(VIEW_PATH, () => new Promise<AgentSessionView>((resolve) => answers.push(resolve)))
    const { result } = mount(SESSION)
    await waitFor(() => expect(viewGets()).toBe(2))
    act(() => source().emit(delta("first "), "3-0"))

    // A second open while the first open's fetch is pending abandons that fetch and fetches again.
    act(() => source().open())
    await waitFor(() => expect(viewGets()).toBe(3))
    act(() => source().emit(delta("second"), "4-0"))

    answers[1](view({ name: "first open" }))
    await act(async () => {})
    expect(result.current.data).toBeUndefined()

    answers[2](view({ name: "second open" }))
    await waitFor(() => expect(result.current.data?.name).toBe("second open"))
    expect(textOf(result.current.data)).toBe("first second")
    expect(result.current.data?.seq).toBe("4-0")
  })

  it("writes nothing when the open's fetch lands after an unmount", async () => {
    const answers: ((body: AgentSessionView) => void)[] = []
    http.route(VIEW_PATH, () => new Promise<AgentSessionView>((resolve) => answers.push(resolve)))
    const { unmount } = mount(SESSION)
    await waitFor(() => expect(viewGets()).toBe(2))
    act(() => source().emit(delta("live"), "3-0"))
    const writes = vi.spyOn(client, "setQueryData")

    unmount()
    expect(source().closed).toBe(true)
    answers[1](view())
    await act(async () => {})
    expect(writes).not.toHaveBeenCalled()
  })

  it("keeps buffering over a rejected open snapshot, closes the source and fetches afresh on the reopen", async () => {
    const reconnects = holdReconnects()
    const { result } = await mounted()
    act(() => source().emit(delta("live"), "5-0"))
    await waitFor(() => expect(textOf(result.current.data)).toBe("live"))

    // A reconnect whose snapshot fails: the frames sent during the gap (6-0 to 8-0) never arrive here.
    const answers: ((body: unknown) => void)[] = []
    http.route(VIEW_PATH, () => new Promise<unknown>((resolve) => answers.push(resolve)), 500)
    act(() => source().open())
    await waitFor(() => expect(viewGets()).toBe(3))
    act(() => source().emit(delta(" more"), "9-0"))
    http.route(
      VIEW_PATH,
      view({ name: "after reopen", seq: "8-0", messages: [row("m1", { parts_seq: "8-0" })] }),
    )

    answers[0]({ detail: "boom" })
    await waitFor(() => expect(source().closed).toBe(true))
    // The buffer stays held: the pre-disconnect view is not moved past the gap.
    expect(client.getQueryData<AgentSessionView>(agentKeys.session(SESSION))?.seq).toBe("5-0")
    expect(ScriptedEventSource.instances).toHaveLength(1)

    act(() => reconnects.fire())
    expect(ScriptedEventSource.instances).toHaveLength(2)
    await waitFor(() => expect(result.current.data?.name).toBe("after reopen"))
    expect(textOf(result.current.data)).toBe(" more")
    expect(result.current.data?.seq).toBe("9-0")
  })

  it("holds a frame on the reconnected source until that open's snapshot lands", async () => {
    const reconnects = holdReconnects()
    const { result } = await mounted()
    const answers: ((body: unknown) => void)[] = []
    http.route(VIEW_PATH, () => new Promise<unknown>((resolve) => answers.push(resolve)), 500)
    act(() => source().open())
    await waitFor(() => expect(viewGets()).toBe(3))
    http.route(VIEW_PATH, () => new Promise<unknown>((resolve) => answers.push(resolve)))
    answers[0]({ detail: "boom" })
    await waitFor(() => expect(source().closed).toBe(true))
    act(() => reconnects.fire())
    expect(ScriptedEventSource.instances).toHaveLength(2)

    act(() => source().open())
    await waitFor(() => expect(viewGets()).toBe(4))
    act(() => source().emit(delta("gap"), "9-0"))
    await act(async () => {
      await new Promise((r) => setTimeout(r, FLUSH_MS * 3))
    })
    // Reads the cache, since a late observer notification would let a written frame pass.
    expect(textOf(client.getQueryData<AgentSessionView>(agentKeys.session(SESSION)))).toBe("")

    answers[1](view({ seq: "8-0", messages: [row("m1", { parts_seq: "8-0" })] }))
    await waitFor(() => expect(textOf(result.current.data)).toBe("gap"))
  })

  it("reopens nothing when the open's fetch is rejected after an unmount", async () => {
    const answers: ((body: unknown) => void)[] = []
    http.route(VIEW_PATH, () => new Promise<unknown>((resolve) => answers.push(resolve)), 500)
    // Unobserved after the unmount, the query would otherwise be collected before its error is readable.
    client.setQueryDefaults(agentKeys.session(SESSION), { gcTime: Infinity })
    const reconnects = holdReconnects()
    const { unmount } = mount(SESSION)
    await waitFor(() => expect(viewGets()).toBe(2))

    unmount()
    // The unmount aborts the open's fetch, so the late rejection lands on a query nobody reads.
    await waitFor(() =>
      expect(client.getQueryState(agentKeys.session(SESSION))?.fetchStatus).toBe("idle"),
    )
    answers[1]({ detail: "boom" })
    await act(async () => {})
    expect(client.getQueryState(agentKeys.session(SESSION))?.status).toBe("pending")
    expect(reconnects.pending).toBe(0)
    expect(ScriptedEventSource.instances).toHaveLength(1)
  })

  it("keeps buffering over an open snapshot a competing invalidation cancelled, until its replacement lands", async () => {
    const { result } = await mounted()
    const answers: ((body: AgentSessionView) => void)[] = []
    http.route(VIEW_PATH, () => new Promise<AgentSessionView>((resolve) => answers.push(resolve)))
    act(() => source().open())
    await waitFor(() => expect(viewGets()).toBe(3))
    act(() => source().emit(delta("live"), "5-0"))

    // An invalidation under the key while the open's snapshot is in flight cancels it and fetches again.
    void client.invalidateQueries({ queryKey: agentKeys.session(SESSION) })
    await waitFor(() => expect(viewGets()).toBe(4))
    answers[0](view({ name: "cancelled" }))
    await act(async () => {})
    expect(result.current.data?.name).toBe("Session")
    expect(textOf(result.current.data)).toBe("")

    answers[1](view({ name: "replacement", seq: "4-0" }))
    await waitFor(() => expect(result.current.data?.name).toBe("replacement"))
    expect(textOf(result.current.data)).toBe("live")
    expect(result.current.data?.seq).toBe("5-0")
  })

  it("drops a live frame at or below the row's parts_seq and lands one after it", async () => {
    http.route(VIEW_PATH, view({ messages: [row("m1", { parts_seq: "4-0" })] }))
    const { result } = await mounted()

    act(() => source().emit(delta("old"), "3-0"))
    await waitFor(() => expect(result.current.data?.seq).toBe("3-0"))
    expect(textOf(result.current.data)).toBe("")

    act(() => source().emit(delta("new"), "5-0"))
    await waitFor(() => expect(textOf(result.current.data)).toBe("new"))
  })

  it("refetches on a second open and keeps live text over a fresh view with an older parts_seq", async () => {
    const { result } = await mounted()
    act(() => source().emit(delta("live"), "5-0"))
    await waitFor(() => expect(textOf(result.current.data)).toBe("live"))

    act(() => source().open())
    await waitFor(() => expect(viewGets()).toBe(3))
    await waitFor(() => expect(result.current.isFetching).toBe(false))
    expect(textOf(result.current.data)).toBe("live")
    expect(result.current.data?.seq).toBe("5-0")
  })

  it("lands the deltas before a flush tick as one update", async () => {
    const { result } = await mounted()
    vi.useFakeTimers()
    const writes = vi.spyOn(client, "setQueryData")

    act(() => {
      source().emit(delta("a"))
      source().emit(delta("b"))
      source().emit(delta("c"))
    })
    expect(writes).not.toHaveBeenCalled()
    expect(textOf(result.current.data)).toBe("")

    act(() => vi.advanceTimersByTime(FLUSH_MS))
    expect(writes).toHaveBeenCalledTimes(1)
    // TanStack notifies observers on a zero timeout of its own.
    act(() => vi.runOnlyPendingTimers())
    expect(textOf(result.current.data)).toBe("abc")
  })

  it("carries a settled message frame's failure and tokens into the row", async () => {
    const { result } = await mounted()
    const failure = { kind: "provider" as const, message: "boom", status: 500 }
    act(() =>
      source().emit(
        settledFrame("m1", "error", { failure, input_tokens: 3, output_tokens: 4 }),
        "6-0",
      ),
    )
    await waitFor(() => expect(result.current.data?.messages?.[0].status).toBe("error"))
    expect(result.current.data?.messages?.[0]).toMatchObject({
      failure,
      input_tokens: 3,
      output_tokens: 4,
      parts_seq: "6-0",
    })
  })

  it("replaces the monitor list on a monitors frame", async () => {
    http.route(VIEW_PATH, view({ monitors: [monitor("a")] }))
    const { result } = await mounted()
    act(() => source().emit({ event: "monitors", monitors: [monitor("b"), monitor("c")] }))
    await waitFor(() => expect(result.current.data?.monitors?.map((m) => m.id)).toEqual(["b", "c"]))
  })

  it("invalidates a tool-result's effect keys once per tool id", async () => {
    const seen = recordInvalidations(client)
    const { result } = await mounted(SESSION, PROJECT)

    act(() => source().emit(toolResult("t1", ["reports", "workflow"]), "6-0"))
    await waitFor(() => expect(seen).toEqual([reportKeys.lists(), projectKeys.detail(PROJECT)]))

    // A reconnect may redeliver the same tool result; the effects fired already.
    act(() => source().emit(toolResult("t1", ["reports", "runs"]), "7-0"))
    await waitFor(() => expect(result.current.data?.seq).toBe("7-0"))
    expect(seen).toHaveLength(2)

    act(() => source().emit(toolResult("t2", ["runs"]), "8-0"))
    await waitFor(() => expect(seen).toHaveLength(4))
    expect(seen.slice(2)).toEqual([runKeys.lists(), adminKeys.runs()])
  })

  it("invalidates the named report's detail once per report-ref part", async () => {
    const seen = recordInvalidations(client)
    const { result } = await mounted(SESSION, PROJECT)
    const reportRef = (index: number): WireFrame => ({
      event: "part",
      message_id: "m1",
      index,
      part: { type: "report-ref", report_id: "r7", name: "Overview" },
    })

    act(() => source().emit(reportRef(0), "6-0"))
    await waitFor(() => expect(seen).toEqual([reportKeys.detail("r7")]))

    act(() => source().emit(reportRef(0), "7-0"))
    await waitFor(() => expect(result.current.data?.seq).toBe("7-0"))
    expect(seen).toHaveLength(1)
  })

  describe("onChartRef", () => {
    const chartRef = (message_id: string, index: number, project_id = PROJECT): WireFrame => ({
      event: "part",
      message_id,
      index,
      part: {
        type: "chart-ref",
        entry_id: "e1",
        project_id,
        scope_id: "n1",
        scope_kind: "network",
        title: "Chart",
      },
    })

    it("fires once per part of the active project, skipping other projects and redelivery", async () => {
      const onChartRef = vi.fn()
      const { result } = await mounted(SESSION, PROJECT, { onChartRef })

      act(() => source().emit(chartRef("m1", 0), "6-0"))
      await waitFor(() => expect(onChartRef).toHaveBeenCalledTimes(1))
      expect(onChartRef.mock.calls[0][0]).toMatchObject({ type: "chart-ref", scope_id: "n1" })

      act(() => source().emit(chartRef("m1", 0), "7-0"))
      act(() => source().emit(chartRef("m1", 1, "other"), "8-0"))
      act(() => source().emit(chartRef("m1", 2), "9-0"))
      await waitFor(() => expect(result.current.data?.seq).toBe("9-0"))
      expect(onChartRef).toHaveBeenCalledTimes(2)
    })

    it("stays quiet for parts already in the snapshot", async () => {
      const onChartRef = vi.fn()
      http.route(
        VIEW_PATH,
        view({
          messages: [
            row("m1", {
              parts: {
                version: 1,
                parts: [
                  {
                    type: "chart-ref",
                    entry_id: "e1",
                    project_id: PROJECT,
                    scope_id: "n1",
                    scope_kind: "network",
                    title: "Chart",
                  },
                ],
              },
            }),
          ],
        }),
      )
      await mounted(SESSION, PROJECT, { onChartRef })
      expect(onChartRef).not.toHaveBeenCalled()
    })
  })

  it("renames the view and the session list on a session frame", async () => {
    const summary: AgentSessionSummary = {
      id: SESSION,
      model: "sonnet",
      name: "Session",
      project_id: PROJECT,
      updated_at: "2026-01-01T00:00:00Z",
    }
    seed(agentKeys.sessionList(undefined), [summary])
    const { result } = await mounted()

    act(() =>
      source().emit({
        event: "session",
        name: "Renamed",
        model: "sonnet",
        skills: ["study"],
      }),
    )
    await waitFor(() => expect(result.current.data?.name).toBe("Renamed"))
    expect(result.current.data?.skills).toEqual(["study"])
    expect(
      client.getQueryData<AgentSessionSummary[]>(agentKeys.sessionList(undefined))?.[0].name,
    ).toBe("Renamed")
  })

  it("patches the project row and list on a project frame and nothing else", async () => {
    const list: ProjectListResponse = {
      data: [project()],
      meta: { count: 1, limit: 50, offset: 0, total: 1 },
    }
    seed(projectKeys.detail(PROJECT), project())
    seed(projectKeys.list({}), list)
    await mounted()

    act(() => source().emit({ event: "project", project_id: PROJECT, name: "Named" }))
    await waitFor(() =>
      expect(client.getQueryData<ProjectResponse>(projectKeys.detail(PROJECT))).toMatchObject({
        name: "Named",
        name_is_default: false,
      }),
    )
    expect(client.getQueryData<ProjectListResponse>(projectKeys.list({}))?.data[0]).toMatchObject({
      name: "Named",
      name_is_default: false,
    })
  })

  it("drops a malformed frame and keeps the stream open", async () => {
    const error = vi.spyOn(console, "error").mockImplementation(() => {})
    const { result } = await mounted()

    act(() => source().emitRaw("text-delta", "{not json"))
    act(() => source().emit(delta("ok")))
    await waitFor(() => expect(textOf(result.current.data)).toBe("ok"))
    expect(error).toHaveBeenCalledTimes(1)
    expect(source().closed).toBe(false)
  })

  it("reopens a fatally closed stream after 1 s, and the reopen refetches", async () => {
    await mounted()
    vi.useFakeTimers()

    act(() => source().fail())
    act(() => vi.advanceTimersByTime(999))
    expect(ScriptedEventSource.instances).toHaveLength(1)

    act(() => vi.advanceTimersByTime(1))
    expect(ScriptedEventSource.instances).toHaveLength(2)
    expect(source().url).toBe(STREAM_PATH)

    vi.useRealTimers()
    await waitFor(() => expect(viewGets()).toBe(3))
    expect(source().readyState).toBe(ScriptedEventSource.OPEN)
  })

  it("stops reopening once unmounted", async () => {
    const { unmount } = await mounted()
    vi.useFakeTimers()
    act(() => source().fail())
    unmount()
    act(() => vi.advanceTimersByTime(1000))
    expect(ScriptedEventSource.instances).toHaveLength(1)
  })

  it("leaves a browser-side drop to the browser", async () => {
    await mounted()
    vi.useFakeTimers()
    act(() => source().drop())
    act(() => vi.advanceTimersByTime(1000))
    expect(ScriptedEventSource.instances).toHaveLength(1)
    expect(source().closed).toBe(false)
  })
})
