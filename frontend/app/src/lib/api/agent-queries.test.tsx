/**
 * The agent hooks' real behaviour: which endpoint a write lands on, which cache
 * keys it invalidates, and where a session create navigates to. Mirrors
 * queries.mutations.test.tsx.
 */
import { renderHook, waitFor } from "@testing-library/react"
import { useLocation } from "react-router"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { recordInvalidations, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import {
  useAgentMessages,
  useAgentSessions,
  useCreateAgentSession,
  useDeleteAgentSession,
  useSendAgentMessage,
} from "./queries"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

function setup<T>(hook: () => T) {
  const client = testQueryClient()
  const invalidated = recordInvalidations(client)
  const { result } = renderHook(hook, { wrapper: wrapper(client) })
  return { result, invalidated, client }
}

function setupWithLocation<T>(hook: () => T) {
  const client = testQueryClient()
  const invalidated = recordInvalidations(client)
  const { result } = renderHook(() => ({ hook: hook(), location: useLocation() }), {
    wrapper: wrapper(client),
  })
  return { result, invalidated, client }
}

const keys = (invalidated: unknown[][]) => invalidated.map((k) => JSON.stringify(k))

describe("useAgentSessions", () => {
  it("GETs the session list", async () => {
    http.reply([{ id: "s1", name: "Session 1" }])
    const { result } = setup(() => useAgentSessions())
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.last()).toMatchObject({ method: "GET", path: "/api/v1/agent/sessions/" })
  })
})

describe("useAgentMessages", () => {
  it("GETs the session's messages when a session id is given", async () => {
    http.reply([])
    const { result } = setup(() => useAgentMessages("s1"))
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.last()).toMatchObject({ method: "GET", path: "/api/v1/agent/sessions/s1/messages" })
  })

  it("stays disabled without a session id", () => {
    const { result } = setup(() => useAgentMessages(undefined))
    expect(result.current.isFetching).toBe(false)
    expect(result.current.isPending).toBe(true)
  })
})

describe("useSendAgentMessage", () => {
  it("posts the content and invalidates that session's messages", async () => {
    const { result, invalidated } = setup(() => useSendAgentMessage("s1"))
    result.current.mutate("Hello there")

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.last()).toMatchObject({
      method: "POST",
      path: "/api/v1/agent/sessions/s1/messages",
      body: { content: "Hello there" },
    })
    expect(keys(invalidated)).toEqual([`["agent-messages","s1"]`])
  })
})

describe("useCreateAgentSession", () => {
  it("posts a new session and navigates to its assistant page", async () => {
    http.reply({ id: "s9", name: "New session" })
    const { result, invalidated } = setupWithLocation(() => useCreateAgentSession())
    result.current.hook.mutate(undefined)

    await waitFor(() => expect(result.current.hook.isSuccess).toBe(true))
    expect(http.last()).toMatchObject({
      method: "POST",
      path: "/api/v1/agent/sessions/",
      body: { name: "New session" },
    })
    expect(keys(invalidated)).toEqual([`["agent-sessions"]`])
    await waitFor(() => expect(result.current.location.pathname).toBe("/assistant/s9"))
  })

  it("passes a given name through instead of the default", async () => {
    http.reply({ id: "s9", name: "Grid capacity" })
    const { result } = setup(() => useCreateAgentSession())
    result.current.mutate("Grid capacity")
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.last()).toMatchObject({ body: { name: "Grid capacity" } })
  })
})

describe("useDeleteAgentSession", () => {
  it("removes the session's cached messages and refreshes the session list", async () => {
    const { result, invalidated, client } = setup(() => useDeleteAgentSession())
    client.setQueryData(["agent-messages", "s1"], [{ id: "m1" }])

    result.current.mutate("s1")
    await waitFor(() => expect(result.current.isSuccess).toBe(true))

    expect(http.last()).toMatchObject({ method: "DELETE", path: "/api/v1/agent/sessions/s1" })
    expect(client.getQueryData(["agent-messages", "s1"])).toBeUndefined()
    expect(keys(invalidated)).toEqual([`["agent-sessions"]`])
  })
})
