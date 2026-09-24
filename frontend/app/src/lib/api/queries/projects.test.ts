/**
 * useWorkflowStatus: polls while cloning, and invalidates the project query
 * exactly when a poll observes the clone land (cloning -> ready), since that
 * is the only point the project row's own workflow_url/workflow_sha change.
 */
import { renderHook, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { recordInvalidations, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { keys } from "./keys"
import { useWorkflowStatus } from "./projects"

const PROJECT_ID = "p1"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

afterEach(() => {
  vi.useRealTimers()
})

describe("useWorkflowStatus", () => {
  it("invalidates the project once a poll observes cloning flip to ready", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    http.route(`/api/v1/projects/${PROJECT_ID}/workflow`, {
      status: "cloning",
      error: null,
      workflow_url: null,
      workflow_sha: null,
      branch: null,
    })
    const client = testQueryClient()
    const invalidations = recordInvalidations(client)
    const { result } = renderHook(() => useWorkflowStatus(PROJECT_ID), { wrapper: wrapper(client) })

    await waitFor(() => expect(result.current.data?.status).toBe("cloning"))
    expect(invalidations).not.toContainEqual(keys.project(PROJECT_ID))

    http.route(`/api/v1/projects/${PROJECT_ID}/workflow`, {
      status: "ready",
      error: null,
      workflow_url: "https://github.com/example/repo",
      workflow_sha: "abc123",
      branch: "main",
    })
    await vi.advanceTimersByTimeAsync(2000)

    await waitFor(() => expect(result.current.data?.status).toBe("ready"))
    expect(invalidations).toContainEqual(keys.project(PROJECT_ID))
  })

  it("does not invalidate the project when it loads straight into ready", async () => {
    http.route(`/api/v1/projects/${PROJECT_ID}/workflow`, {
      status: "ready",
      error: null,
      workflow_url: "https://github.com/example/repo",
      workflow_sha: "abc123",
      branch: "main",
    })
    const client = testQueryClient()
    const invalidations = recordInvalidations(client)
    const { result } = renderHook(() => useWorkflowStatus(PROJECT_ID), { wrapper: wrapper(client) })

    await waitFor(() => expect(result.current.data?.status).toBe("ready"))
    expect(invalidations).not.toContainEqual(keys.project(PROJECT_ID))
  })
})
