/**
 * dispatchTarget and parseEnvelope are pure parsing helpers; useSubagentTurn
 * mirrors ChatPane's live/persisted handover for a child session, so its tests
 * drive the same ScriptedEventSource rig against a session's own message list.
 */
import { act, renderHook, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { AgentMessageResponse } from "@/lib/api/client"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { dispatchTarget, parseEnvelope, useSubagentTurn } from "./subagent"

type ScriptedEvent = [type: string, data?: unknown]

/** An EventSource that replays a scripted turn once the hook has subscribed. */
class ScriptedEventSource {
  static instances: ScriptedEventSource[] = []
  static script: ScriptedEvent[] = []
  url: string
  closed = false
  private listeners = new Map<string, ((e: MessageEvent) => void)[]>()

  constructor(url: string) {
    this.url = url
    ScriptedEventSource.instances.push(this)
    queueMicrotask(() => {
      for (const [type, data] of ScriptedEventSource.script) this.emit(type, data)
    })
  }

  addEventListener(type: string, fn: (e: MessageEvent) => void) {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), fn])
  }

  removeEventListener(type: string, fn: (e: MessageEvent) => void) {
    this.listeners.set(type, (this.listeners.get(type) ?? []).filter((l) => l !== fn))
  }

  close() {
    this.closed = true
  }

  emit(type: string, data?: unknown) {
    const payload = data === undefined ? undefined : JSON.stringify(data)
    for (const fn of this.listeners.get(type) ?? []) fn({ data: payload } as MessageEvent)
  }
}

let http: FetchStub
const MESSAGES_PATH = "/api/v1/agent/sessions/child-1/messages"

beforeEach(() => {
  http = stubFetch()
  ScriptedEventSource.instances = []
  ScriptedEventSource.script = []
  vi.stubGlobal("EventSource", ScriptedEventSource)
})

afterEach(() => {
  vi.unstubAllGlobals()
})

const streamingMessage: AgentMessageResponse = {
  id: "m2",
  role: "assistant",
  parts: { version: 1, parts: [] },
  status: "streaming",
  created_at: "2026-08-17T09:30:00Z",
}

const renderSubagentTurn = (sessionId: string | null, onSettled?: () => void) => {
  const client = testQueryClient()
  return renderHook(() => useSubagentTurn(sessionId, onSettled), { wrapper: wrapper(client) })
}

describe("dispatchTarget", () => {
  it("reads the session id off a dispatched tool-result summary", () => {
    expect(dispatchTarget(JSON.stringify({ status: "dispatched", session_id: "child-1" }))).toBe(
      "child-1",
    )
  })

  it("rejects plain prose", () => {
    expect(dispatchTarget("Dispatched to the network specialist")).toBeNull()
  })

  it("rejects well-formed JSON missing the dispatched marker", () => {
    expect(dispatchTarget(JSON.stringify({ status: "ok", session_id: "child-1" }))).toBeNull()
  })

  it("rejects a dispatched status with a non-string session id", () => {
    expect(dispatchTarget(JSON.stringify({ status: "dispatched", session_id: 42 }))).toBeNull()
  })
})

describe("parseEnvelope", () => {
  it("fills every field from a well-formed envelope", () => {
    expect(
      parseEnvelope({
        output: "42 GW",
        error: null,
        requests: 3,
        input_tokens: 100,
        output_tokens: 50,
      }),
    ).toEqual({ output: "42 GW", error: null, requests: 3, input_tokens: 100, output_tokens: 50 })
  })

  it("defaults missing or mistyped keys to null/0", () => {
    expect(parseEnvelope({})).toEqual({
      output: null,
      error: null,
      requests: 0,
      input_tokens: 0,
      output_tokens: 0,
    })
    expect(
      parseEnvelope({ output: 42, error: 7, requests: "three", input_tokens: null, output_tokens: undefined }),
    ).toEqual({ output: null, error: null, requests: 0, input_tokens: 0, output_tokens: 0 })
  })

  it("keeps an object output as-is", () => {
    expect(parseEnvelope({ output: { capacity_gw: 12 } }).output).toEqual({ capacity_gw: 12 })
  })
})

describe("useSubagentTurn", () => {
  it("exposes the name of the last live tool-call", async () => {
    http.route(MESSAGES_PATH, [streamingMessage], 200)
    ScriptedEventSource.script = [["tool-call", { id: "t1", name: "get_statistics", args: {} }]]

    const { result } = renderSubagentTurn("child-1")

    await waitFor(() => expect(result.current.currentTool).toBe("get_statistics"))
    expect(result.current.phase).toBe("running")
  })

  it("refetches messages and fires onSettled exactly once when the stream settles", async () => {
    http.route(MESSAGES_PATH, [streamingMessage], 200)
    const onSettled = vi.fn()
    renderSubagentTurn("child-1", onSettled)

    await waitFor(() => expect(ScriptedEventSource.instances.length).toBe(1))
    const before = http.requests.filter((r) => r.path === MESSAGES_PATH).length

    act(() => ScriptedEventSource.instances[0].emit("done"))

    await waitFor(() =>
      expect(http.requests.filter((r) => r.path === MESSAGES_PATH).length).toBeGreaterThan(before),
    )
    await waitFor(() => expect(onSettled).toHaveBeenCalledTimes(1))

    // A second settle-shaped event on the same message must not fire again.
    act(() => ScriptedEventSource.instances[0].emit("done"))
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10))
    })
    expect(onSettled).toHaveBeenCalledTimes(1)
  })

  it("reports phase failed with the envelope's error for a failed final message", async () => {
    const failed: AgentMessageResponse = {
      id: "m2",
      role: "assistant",
      parts: {
        version: 1,
        parts: [{ type: "output", envelope: { error: "boom", output: null, requests: 1 } }],
      },
      status: "error",
      created_at: "2026-08-17T09:30:00Z",
    }
    http.route(MESSAGES_PATH, [failed], 200)

    const { result } = renderSubagentTurn("child-1")

    await waitFor(() => expect(result.current.messages).toHaveLength(1))
    expect(result.current.phase).toBe("failed")
    expect(result.current.envelope?.error).toBe("boom")
  })

  it("stays idle with no messages and no session", () => {
    const { result } = renderSubagentTurn(null)
    expect(result.current.phase).toBe("finished")
    expect(result.current.liveMessageId).toBeNull()
    expect(result.current.currentTool).toBeNull()
    expect(result.current.envelope).toBeNull()
  })
})
