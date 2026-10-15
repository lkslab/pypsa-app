/**
 * The agent hooks' real behaviour: which endpoint a write lands on, which cache
 * keys it invalidates, and what a session create reports back. Mirrors
 * queries.mutations.test.tsx.
 */
import { renderHook, waitFor } from "@testing-library/react"
import { useLocation } from "react-router"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { recordInvalidations, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { queryClient } from "./query-client"
import {
  createAgentSession,
  useAgentMessages,
  useAgentSessions,
  useCancelAgentSession,
  useCreateAgentSession,
  useDeleteAgentSession,
  useSendAgentMessage,
  useUpdateAgentSession,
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
  it("posts the content, arms the session's live turn and invalidates its detail and messages", async () => {
    const { result, invalidated } = setup(() => useSendAgentMessage("s1"))
    result.current.mutate({ content: "Hello there", skill: "study" })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.last()).toMatchObject({
      method: "POST",
      path: "/api/v1/agent/sessions/s1/messages",
      body: { content: "Hello there", skill: "study" },
    })
    expect(keys(invalidated)).toEqual([`["agent-sessions","detail","s1"]`, `["agent-messages","s1"]`])
  })
})

describe("useUpdateAgentSession", () => {
  it("patches the model and refreshes the session list", async () => {
    const { result, invalidated } = setup(() => useUpdateAgentSession("s1"))
    result.current.mutate({ model: "claude-haiku-4-5" })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.last()).toMatchObject({
      method: "PATCH",
      path: "/api/v1/agent/sessions/s1",
      body: { model: "claude-haiku-4-5" },
    })
    expect(keys(invalidated)).toEqual([`["agent-sessions"]`, `["project"]`])
  })

  it("resets to the default with a null model", async () => {
    const { result } = setup(() => useUpdateAgentSession("s1"))
    result.current.mutate({ model: null })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.last()).toMatchObject({ body: { model: null } })
  })

  it("patches a rename without touching the model", async () => {
    const { result } = setup(() => useUpdateAgentSession("s1"))
    result.current.mutate({ name: "Levelised cost" })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.last()?.body).toEqual({ name: "Levelised cost" })
  })
})

describe("useCreateAgentSession", () => {
  it("posts a session filed under the project and hands it to the caller", async () => {
    http.reply({ id: "s9", name: "New session", project_id: "p1" })
    const created: string[] = []
    const { result, invalidated } = setupWithLocation(() =>
      useCreateAgentSession({ projectId: "p1", onCreated: (s) => created.push(s.id) }),
    )
    result.current.hook.mutate(undefined)

    await waitFor(() => expect(result.current.hook.isSuccess).toBe(true))
    expect(http.last()).toMatchObject({
      method: "POST",
      path: "/api/v1/agent/sessions/",
    })
    // No name means the server's default, so the body carries only the project.
    expect(http.last()?.body).toEqual({ project_id: "p1" })
    expect(keys(invalidated)).toEqual([`["agent-sessions"]`, `["project","p1","contents"]`])
    expect(created).toEqual(["s9"])
    // The assistant has no page of its own, so nothing navigates.
    expect(result.current.location.pathname).toBe("/")
  })

  it("passes a given name through instead of the default", async () => {
    http.reply({ id: "s9", name: "Grid capacity" })
    const { result } = setup(() => useCreateAgentSession({ projectId: "p1", onCreated: () => {} }))
    result.current.mutate("Grid capacity")
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.last()).toMatchObject({ body: { name: "Grid capacity", project_id: "p1" } })
  })
})

describe("createAgentSession", () => {
  it("posts a session for a project id only learned at call time", async () => {
    http.reply({ id: "s9", name: "New session", project_id: "p1" })
    const invalidated = recordInvalidations(queryClient)
    const session = await createAgentSession("p1")

    expect(http.last()).toMatchObject({
      method: "POST",
      path: "/api/v1/agent/sessions/",
      body: { project_id: "p1" },
    })
    expect(session.id).toBe("s9")
    // Filed under a project, so the sidebar's Chats category (and any other
    // per-project view) must refetch, not just the session list.
    expect(keys(invalidated)).toEqual([`["agent-sessions"]`, `["project","p1","contents"]`])
  })

  it("throws on a refused create rather than returning a half session", async () => {
    http.reply({ detail: "nope" }, 403)
    await expect(createAgentSession("p1")).rejects.toThrow()
  })
})

describe("useCancelAgentSession", () => {
  it("posts to the session's cancel endpoint and refreshes its messages", async () => {
    const { result, invalidated } = setup(() => useCancelAgentSession("s1"))
    result.current.mutate()

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.last()).toMatchObject({ method: "POST", path: "/api/v1/agent/sessions/s1/cancel" })
    expect(keys(invalidated)).toEqual([`["agent-messages","s1"]`])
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
    expect(keys(invalidated)).toEqual([`["agent-sessions"]`, `["project"]`])
  })
})
