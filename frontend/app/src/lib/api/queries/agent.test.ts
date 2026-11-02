/**
 * createAgentSession: the imperative create the new-chat composer calls before a
 * session exists. It forwards a chosen model only when one is given, so a
 * default-model start posts the project id alone.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { components } from "@/lib/api/schema"
import { stubFetch, type FetchStub } from "@/test/query-harness"
import { createAgentSession } from "./agent"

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
    await createAgentSession(PROJECT)
    expect(lastCreate()?.body).toEqual({ project_id: PROJECT })
  })

  it("forwards a chosen model in the body", async () => {
    await createAgentSession(PROJECT, "claude-x")
    expect(lastCreate()?.body).toEqual({ project_id: PROJECT, model: "claude-x" })
  })

  it("omits the model when it is null", async () => {
    await createAgentSession(PROJECT, null)
    expect(lastCreate()?.body).toEqual({ project_id: PROJECT })
  })

  it("resolves the parsed session", async () => {
    await expect(createAgentSession(PROJECT)).resolves.toEqual(session)
  })
})
