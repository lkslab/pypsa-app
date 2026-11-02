/**
 * createAgentSession: the imperative create the new-chat composer calls before a
 * session exists. It forwards a chosen model only when one is given, so a
 * default-model start posts the project id alone.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { components } from "@/lib/api/schema"
import { stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { createAgentSession, sendAgentMessage } from "./agent"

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

const lastCreate = () =>
  http.requests.find((r) => r.method === "POST" && r.path === SESSIONS_PATH)

beforeEach(() => {
  http = stubFetch()
  http.route(SESSIONS_PATH, session, 200)
})

afterEach(() => vi.unstubAllGlobals())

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
})

describe("sendAgentMessage", () => {
  it("posts content and skill to the session's messages path", async () => {
    http.route("/api/v1/agent/sessions/s1/messages", { turn_id: "t1" }, 200)
    await sendAgentMessage("s1", { content: "hi", skill: null })
    expect(http.requests.at(-1)).toMatchObject({
      method: "POST",
      path: "/api/v1/agent/sessions/s1/messages",
      body: { content: "hi", skill: null },
    })
  })

  it("rejects on a refused post", async () => {
    http.route("/api/v1/agent/sessions/s1/messages", { detail: "nope" }, 403)
    await expect(sendAgentMessage("s1", { content: "hi", skill: null })).rejects.toThrow()
  })
})
