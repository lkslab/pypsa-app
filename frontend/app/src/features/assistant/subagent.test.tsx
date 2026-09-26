/**
 * dispatchTarget and parseEnvelope are pure parsing helpers. useSubagentTurn
 * mirrors ChatPane's live/persisted handover for a child session, discovering
 * its live turn through the child session's own `live_message_id` rather than
 * scanning its messages, so its tests script both the session and messages
 * routes and drive the same ScriptedEventSource rig.
 */
import { act, renderHook, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { AgentMessageResponse } from "@/lib/api/client"
import { queryClient } from "@/lib/api/query-client"
import type { components } from "@/lib/api/schema"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import { dispatchTarget, parseEnvelope, useSubagentTurn } from "./subagent"

let http: FetchStub
const SESSION_PATH = "/api/v1/agent/sessions/child-1"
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

type AgentSession = components["schemas"]["AgentSessionResponse"]

const childSession = (over: Partial<AgentSession> = {}): AgentSession => ({
  id: "child-1",
  name: "Investigate solar capacity",
  model: null,
  project_id: "p1",
  created_at: "2026-08-17T09:00:00Z",
  updated_at: "2026-08-17T09:00:00Z",
  monitors: [],
  live_message_id: null,
  ...over,
})

const streamingMessage: AgentMessageResponse = {
  id: "m2",
  role: "assistant",
  parts: { version: 1, parts: [] },
  status: "streaming",
  created_at: "2026-08-17T09:30:00Z",
}

const renderSubagentTurn = (sessionId: string | null) => {
  const client = testQueryClient()
  return renderHook(() => useSubagentTurn(sessionId), { wrapper: wrapper(client) })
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
  it("attaches to the child's live turn via its session's live_message_id, no message scan", async () => {
    http.route(SESSION_PATH, childSession({ live_message_id: "m2" }), 200)
    http.route(MESSAGES_PATH, [streamingMessage], 200)
    ScriptedEventSource.script = [["tool-call", { id: "t1", name: "get_statistics", args: {} }]]

    const { result } = renderSubagentTurn("child-1")

    await waitFor(() => expect(result.current.currentTool).toBe("get_statistics"))
    expect(result.current.phase).toBe("running")
    expect(result.current.liveMessageId).toBe("m2")
  })

  it("reads finished with no live_message_id and no messages streaming", async () => {
    http.route(SESSION_PATH, childSession({ live_message_id: null }), 200)
    http.route(MESSAGES_PATH, [{ ...streamingMessage, status: "complete" }], 200)

    const { result } = renderSubagentTurn("child-1")

    await waitFor(() => expect(result.current.messages).toHaveLength(1))
    expect(result.current.phase).toBe("finished")
    expect(result.current.liveMessageId).toBeNull()
    expect(result.current.currentTool).toBeNull()
  })

  it("clears currentTool once the child settles, even though useAgentTurn keeps its old parts", async () => {
    http.route(SESSION_PATH, childSession({ live_message_id: "m2" }), 200)
    http.route(MESSAGES_PATH, [streamingMessage], 200)
    ScriptedEventSource.script = [["tool-call", { id: "t1", name: "get_statistics", args: {} }]]

    const { result } = renderSubagentTurn("child-1")
    await waitFor(() => expect(result.current.currentTool).toBe("get_statistics"))

    // The child's turn ends; the session route now answers with the id cleared,
    // so a refetch (triggered by the turn-end invalidation) drops liveMessageId.
    http.route(SESSION_PATH, childSession({ live_message_id: null }), 200)
    act(() => ScriptedEventSource.instances[0].emit("done"))

    await waitFor(() => expect(result.current.liveMessageId).toBeNull())
    expect(result.current.currentTool).toBeNull()
  })

  it("invalidates its own messages and session once the stream settles", async () => {
    http.route(SESSION_PATH, childSession({ live_message_id: "m2" }), 200)
    http.route(MESSAGES_PATH, [streamingMessage], 200)
    renderSubagentTurn("child-1")

    await waitFor(() => expect(ScriptedEventSource.instances.length).toBe(1))
    const before = http.requests.filter((r) => r.path === MESSAGES_PATH).length

    act(() => ScriptedEventSource.instances[0].emit("done"))

    await waitFor(() =>
      expect(http.requests.filter((r) => r.path === MESSAGES_PATH).length).toBeGreaterThan(before),
    )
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
    http.route(SESSION_PATH, childSession({ live_message_id: null }), 200)
    http.route(MESSAGES_PATH, [failed], 200)

    const { result } = renderSubagentTurn("child-1")

    await waitFor(() => expect(result.current.messages).toHaveLength(1))
    expect(result.current.phase).toBe("failed")
    expect(result.current.envelope?.error).toBe("boom")
  })

  it("reports phase failed for a cancelled final message", async () => {
    const stopped: AgentMessageResponse = {
      id: "m2",
      role: "assistant",
      parts: { version: 1, parts: [] },
      status: "cancelled",
      created_at: "2026-08-17T09:30:00Z",
    }
    http.route(SESSION_PATH, childSession({ live_message_id: null }), 200)
    http.route(MESSAGES_PATH, [stopped], 200)

    const { result } = renderSubagentTurn("child-1")

    await waitFor(() => expect(result.current.messages).toHaveLength(1))
    expect(result.current.phase).toBe("failed")
  })

  it("stays idle with no session id", () => {
    const { result } = renderSubagentTurn(null)
    expect(result.current.phase).toBe("finished")
    expect(result.current.liveMessageId).toBeNull()
    expect(result.current.currentTool).toBeNull()
    expect(result.current.envelope).toBeNull()
  })

  it("fires every row of the tool-effects table when a ctx is given", async () => {
    http.route(SESSION_PATH, childSession({ live_message_id: "m2" }), 200)
    http.route(MESSAGES_PATH, [streamingMessage], 200)
    ScriptedEventSource.script = [["tool-call", { id: "t1", name: "promote_network", args: {} }]]
    // useAgentTurn applies the tool-effects table against the app's singleton
    // query client, not whatever QueryClientProvider wraps the render tree, so
    // that's what a tool-result's invalidations land on.
    const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries")
    const client = testQueryClient()
    renderHook(() => useSubagentTurn("child-1", { sessionId: "child-1", projectId: "p1" }), {
      wrapper: wrapper(client),
    })
    await waitFor(() => expect(ScriptedEventSource.instances.length).toBe(1))
    act(() =>
      ScriptedEventSource.instances[0].emit("tool-result", { id: "t1", summary: "promoted" }),
    )

    await waitFor(() =>
      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ["networks"] }),
    )
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ["admin", "networks"] })
    invalidateSpy.mockRestore()
  })
})
