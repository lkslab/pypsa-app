/**
 * The agent hooks' real behaviour: which endpoint a write lands on, which cache
 * keys it invalidates, and what a session create reports back. createAgentSession
 * is the imperative create the new-chat composer calls before a session exists;
 * it forwards a chosen model only when one is given.
 */
import { waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it } from "vitest"
import type { components } from "@/lib/api/schema"
import type { MessageContext, Resource } from "@/lib/api/types"
import {
  apiRequests,
  recordInvalidations,
  renderAppHook,
  stubFetch,
  testQueryClient,
  type FetchStub,
} from "@/test/query-harness"
import { adminKeys } from "./admin"
import {
  agentKeys,
  createAgentSession,
  effectKeys,
  sendAgentMessage,
  useAgentSessions,
  useCancelAgentSession,
  useDeleteAgentSession,
  useSendAgentMessage,
  useUpdateAgentSession,
  type QueryKeys,
  type ToolEffectContext,
} from "./agent"
import { boardKeys } from "./boards"
import { networkKeys } from "./networks"
import { projectFilterQ, projectKeys } from "./projects"
import { reportKeys } from "./reports"
import { runKeys } from "./runs"

let http: FetchStub

const SESSIONS_PATH = "/api/v1/agent/sessions/"
const PROJECT = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"

const session: components["schemas"]["AgentSessionView"] = {
  id: "s1",
  name: "New session",
  model: null,
  project_id: PROJECT,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  seq: "0",
}

const lastCreate = () => http.requests.find((r) => r.method === "POST" && r.path === SESSIONS_PATH)

beforeEach(() => {
  http = stubFetch()
  http.route(SESSIONS_PATH, session, 200)
})

const keys = (invalidated: unknown[][]) => invalidated.map((k) => JSON.stringify(k))

describe("createAgentSession", () => {
  it("posts the project id alone when no model is given", async () => {
    await createAgentSession(testQueryClient(), PROJECT)
    expect(lastCreate()?.body).toEqual({ project_id: PROJECT })
  })

  it("forwards a chosen model in the body", async () => {
    await createAgentSession(testQueryClient(), PROJECT, "claude-x")
    expect(lastCreate()?.body).toEqual({ project_id: PROJECT, model: "claude-x" })
  })

  it("omits the model when it is null", async () => {
    await createAgentSession(testQueryClient(), PROJECT, null)
    expect(lastCreate()?.body).toEqual({ project_id: PROJECT })
  })

  it("resolves the parsed session", async () => {
    await expect(createAgentSession(testQueryClient(), PROJECT)).resolves.toEqual(session)
  })

  it("files the session under its project: refreshes the session list and the project's contents", async () => {
    const client = testQueryClient()
    const invalidated = recordInvalidations(client)
    const created = await createAgentSession(client, "p1")

    expect(lastCreate()).toMatchObject({ method: "POST", body: { project_id: "p1" } })
    expect(created.id).toBe("s1")
    // Filed under a project, so the sidebar's Chats category (and any other
    // per-project view) must refetch, not just the session list.
    expect(keys(invalidated)).toEqual([`["agent-sessions"]`, `["project","p1","contents"]`])
  })

  it("prepends the created session to a loaded project list", async () => {
    http.route(SESSIONS_PATH, { ...session, id: "s9", project_id: "p1", updated_at: "t" }, 200)
    const client = testQueryClient()
    client.setQueryData(agentKeys.sessionList(projectFilterQ("p1")), [{ id: "s1" }])
    await createAgentSession(client, "p1")
    const list = client.getQueryData<{ id: string }[]>(agentKeys.sessionList(projectFilterQ("p1")))
    expect(list?.map((s) => s.id)).toEqual(["s9", "s1"])
    expect(list?.[0]).toEqual({
      id: "s9",
      name: "New session",
      model: null,
      project_id: "p1",
      updated_at: "t",
    })
  })

  it("leaves an unloaded list absent", async () => {
    const client = testQueryClient()
    await createAgentSession(client, "p1")
    expect(client.getQueryData(agentKeys.sessionList(projectFilterQ("p1")))).toBeUndefined()
  })

  it("throws on a refused create rather than returning a half session", async () => {
    http.route(SESSIONS_PATH, { detail: "nope" }, 403)
    await expect(createAgentSession(testQueryClient(), "p1")).rejects.toThrow()
  })
})

describe("useAgentSessions", () => {
  it("GETs the session list", async () => {
    http.route(SESSIONS_PATH, [session])
    const { result } = renderAppHook(() => useAgentSessions(), { stub: http })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(apiRequests(http).at(-1)).toMatchObject({ method: "GET", path: SESSIONS_PATH })
  })
})

const NO_CONTEXT: MessageContext = { focused: null, open: [] }

describe("useSendAgentMessage", () => {
  it("posts the content and invalidates nothing, the stream announces the new rows", async () => {
    http.route("/api/v1/agent/sessions/s1/messages", { turn_id: "t1" }, 200)
    const { result, client } = renderAppHook(() => useSendAgentMessage("s1"), { stub: http })
    const invalidated = recordInvalidations(client)
    result.current.mutate({ content: "Hello there", skill: "study", context: NO_CONTEXT })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(apiRequests(http).at(-1)).toMatchObject({
      method: "POST",
      path: "/api/v1/agent/sessions/s1/messages",
      body: { content: "Hello there", skill: "study" },
    })
    expect(keys(invalidated)).toEqual([])
  })
})

describe("useUpdateAgentSession", () => {
  const route = () => http.route("/api/v1/agent/sessions/s1", session)

  it("patches the model and refreshes the session list", async () => {
    route()
    const { result, client } = renderAppHook(() => useUpdateAgentSession("s1"), { stub: http })
    const invalidated = recordInvalidations(client)
    result.current.mutate({ model: "claude-haiku-4-5" })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(apiRequests(http).at(-1)).toMatchObject({
      method: "PATCH",
      path: "/api/v1/agent/sessions/s1",
      body: { model: "claude-haiku-4-5" },
    })
    expect(keys(invalidated)).toEqual([`["agent-sessions"]`, `["project"]`])
  })

  it("resets to the default with a null model", async () => {
    route()
    const { result } = renderAppHook(() => useUpdateAgentSession("s1"), { stub: http })
    result.current.mutate({ model: null })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(apiRequests(http).at(-1)).toMatchObject({ body: { model: null } })
  })

  it("patches a rename without touching the model", async () => {
    route()
    const { result } = renderAppHook(() => useUpdateAgentSession("s1"), { stub: http })
    result.current.mutate({ name: "Levelised cost" })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(apiRequests(http).at(-1)?.body).toEqual({ name: "Levelised cost" })
  })
})

describe("useCancelAgentSession", () => {
  it("posts to the session's cancel endpoint and invalidates nothing", async () => {
    http.route("/api/v1/agent/sessions/s1/cancel", { message: "cancelled" }, 200)
    const { result, client } = renderAppHook(() => useCancelAgentSession("s1"), { stub: http })
    const invalidated = recordInvalidations(client)
    result.current.mutate()

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(apiRequests(http).at(-1)).toMatchObject({
      method: "POST",
      path: "/api/v1/agent/sessions/s1/cancel",
    })
    expect(keys(invalidated)).toEqual([])
  })
})

describe("useDeleteAgentSession", () => {
  it("removes the session's cached view and refreshes the session list", async () => {
    http.route("/api/v1/agent/sessions/s1", null, 204)
    const { result, client } = renderAppHook(() => useDeleteAgentSession(), { stub: http })
    const invalidated = recordInvalidations(client)
    client.setQueryData(agentKeys.session("s1"), { id: "s1" })

    result.current.mutate("s1")
    await waitFor(() => expect(result.current.isSuccess).toBe(true))

    expect(apiRequests(http).at(-1)).toMatchObject({
      method: "DELETE",
      path: "/api/v1/agent/sessions/s1",
    })
    expect(client.getQueryData(agentKeys.session("s1"))).toBeUndefined()
    expect(keys(invalidated)).toEqual([`["agent-sessions"]`, `["project"]`])
  })
})

describe("sendAgentMessage", () => {
  it("posts content and skill to the session's messages path", async () => {
    http.route("/api/v1/agent/sessions/s1/messages", { turn_id: "t1" }, 200)
    const context: MessageContext = { focused: { kind: "report", id: "r1" }, open: [] }
    await sendAgentMessage("s1", { content: "hi", skill: null, context })
    expect(http.requests.at(-1)).toMatchObject({
      method: "POST",
      path: "/api/v1/agent/sessions/s1/messages",
      body: { content: "hi", skill: null, context },
    })
  })

  it("rejects on a refused post", async () => {
    http.route("/api/v1/agent/sessions/s1/messages", { detail: "nope" }, 403)
    await expect(
      sendAgentMessage("s1", { content: "hi", skill: null, context: NO_CONTEXT }),
    ).rejects.toThrow()
  })
})

const full: ToolEffectContext = { sessionId: "s1", projectId: "p1" }
const bare: ToolEffectContext = { sessionId: "s1" }

describe("effectKeys", () => {
  it("maps each resource to its keys with a project", () => {
    const expected = {
      runs: [runKeys.lists(), adminKeys.runs()],
      session: [agentKeys.session("s1")],
      "project-contents": [projectKeys.contents("p1")],
      workflow: [projectKeys.detail("p1")],
      workdir: [projectKeys.workdirRoot("p1")],
      networks: [networkKeys.list("p1")],
      reports: [reportKeys.lists()],
      boards: [boardKeys.all("p1")],
      study: [agentKeys.study("s1")],
    } satisfies Record<Resource, QueryKeys>
    for (const [resource, want] of Object.entries(expected) as [Resource, QueryKeys][])
      expect(effectKeys([resource], full), resource).toEqual(want)
  })

  it("drops the project-scoped resources without a project and falls back to the report root", () => {
    expect(
      effectKeys(["project-contents", "workflow", "workdir", "networks", "boards"], bare),
    ).toEqual([])
    expect(effectKeys(["runs", "session"], bare)).toEqual([
      runKeys.lists(),
      adminKeys.runs(),
      agentKeys.session("s1"),
    ])
  })

  it("invalidates nothing for an empty touched list", () => {
    expect(effectKeys([], full)).toEqual([])
  })

  it("unions the resources' keys, deduplicated by key identity", () => {
    const union = effectKeys(["runs", "session", "runs", "reports", "reports"], full)
    expect(union).toEqual([
      runKeys.lists(),
      adminKeys.runs(),
      agentKeys.session("s1"),
      reportKeys.lists(),
    ])
  })
})
