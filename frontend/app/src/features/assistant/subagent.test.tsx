/**
 * dispatchTarget and parseEnvelope are pure parsing helpers. useSubagentTurn
 * mirrors ChatPane's live/persisted handover for a child session, so its tests
 * drive the same ScriptedEventSource rig against a session's own message list.
 */
import { act, renderHook, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { AgentMessageResponse } from "@/lib/api/client"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import { dispatchTarget, parseEnvelope, useSubagentTurn } from "./subagent"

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

  it("clears currentTool once the child settles, even though useAgentTurn keeps its old parts", async () => {
    http.route(MESSAGES_PATH, [streamingMessage], 200)
    ScriptedEventSource.script = [["tool-call", { id: "t1", name: "get_statistics", args: {} }]]

    const { result } = renderSubagentTurn("child-1")
    await waitFor(() => expect(result.current.currentTool).toBe("get_statistics"))

    // Settle, then have the refetch report the message as complete so
    // liveMessageId clears - useAgentTurn itself never empties turn.parts,
    // so currentTool must be gated on liveMessageId rather than turn.parts.
    http.route(MESSAGES_PATH, [{ ...streamingMessage, status: "complete" }], 200)
    act(() => ScriptedEventSource.instances[0].emit("done"))

    await waitFor(() => expect(result.current.liveMessageId).toBeNull())
    expect(result.current.currentTool).toBeNull()
  })

  it("refetches messages once the stream settles", async () => {
    http.route(MESSAGES_PATH, [streamingMessage], 200)
    renderSubagentTurn("child-1")

    await waitFor(() => expect(ScriptedEventSource.instances.length).toBe(1))
    const before = http.requests.filter((r) => r.path === MESSAGES_PATH).length

    act(() => ScriptedEventSource.instances[0].emit("done"))

    await waitFor(() =>
      expect(http.requests.filter((r) => r.path === MESSAGES_PATH).length).toBeGreaterThan(before),
    )
  })

  it("guards onSettled with a ref so a re-run of the settle effect does not refire it", async () => {
    http.route(MESSAGES_PATH, [streamingMessage], 200)
    const onSettledA = vi.fn()
    const client = testQueryClient()
    const { rerender } = renderHook(({ onSettled }) => useSubagentTurn("child-1", onSettled), {
      wrapper: wrapper(client),
      initialProps: { onSettled: onSettledA },
    })

    await waitFor(() => expect(ScriptedEventSource.instances.length).toBe(1))
    act(() => ScriptedEventSource.instances[0].emit("done"))
    await waitFor(() => expect(onSettledA).toHaveBeenCalledTimes(1))

    // A fresh onSettled identity forces the settle effect to re-run for the
    // same already-settled message id. The settledRef guard must still
    // swallow it rather than calling the new callback.
    const onSettledB = vi.fn()
    rerender({ onSettled: onSettledB })
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10))
    })

    expect(onSettledB).not.toHaveBeenCalled()
    expect(onSettledA).toHaveBeenCalledTimes(1)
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

  it("reports phase failed for a cancelled final message", async () => {
    const stopped: AgentMessageResponse = {
      id: "m2",
      role: "assistant",
      parts: { version: 1, parts: [] },
      status: "cancelled",
      created_at: "2026-08-17T09:30:00Z",
    }
    http.route(MESSAGES_PATH, [stopped], 200)

    const { result } = renderSubagentTurn("child-1")

    await waitFor(() => expect(result.current.messages).toHaveLength(1))
    expect(result.current.phase).toBe("failed")
  })

  it("stays idle with no messages and no session", () => {
    const { result } = renderSubagentTurn(null)
    expect(result.current.phase).toBe("finished")
    expect(result.current.liveMessageId).toBeNull()
    expect(result.current.currentTool).toBeNull()
    expect(result.current.envelope).toBeNull()
  })

  it("fires onSettled once when it mounts against an already-terminal child", async () => {
    http.route(MESSAGES_PATH, [{ ...streamingMessage, status: "complete" }], 200)
    const onSettled = vi.fn()

    const { result } = renderSubagentTurn("child-1", onSettled)

    await waitFor(() => expect(result.current.phase).toBe("finished"))
    await waitFor(() => expect(onSettled).toHaveBeenCalledTimes(1))

    // Stays at one call - no live message ever armed, so the streaming->terminal
    // settle effect never runs for this session.
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10))
    })
    expect(onSettled).toHaveBeenCalledTimes(1)
  })

  it("never fires onSettled before the child's messages have loaded", async () => {
    const onSettled = vi.fn()
    renderSubagentTurn(null, onSettled)

    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10))
    })
    expect(onSettled).not.toHaveBeenCalled()
  })
})
