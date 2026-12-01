/** useNewProject: the create body carries a model only when one is given. */
import { act, waitFor } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { apiRequests, renderAppHook, stubFetch } from "@/test/query-harness"
import { useNewProject } from "./new-project"

const created = () => {
  const stub = stubFetch()
  stub.route("/api/v1/projects/", { id: "p9", name: "Untitled project 1" }, 201)
  return stub
}

const posts = (stub: ReturnType<typeof stubFetch>) =>
  apiRequests(stub).filter((r) => r.method === "POST" && r.path === "/api/v1/projects/")

describe("useNewProject", () => {
  it("sends an empty body without a model", async () => {
    const stub = created()
    const { result } = renderAppHook(() => useNewProject(), { stub })
    act(() => result.current.start())
    await waitFor(() => expect(posts(stub)).toHaveLength(1))
    expect(posts(stub)[0].body).toEqual({})
  })

  it("sends the chosen registry id", async () => {
    const stub = created()
    const { result } = renderAppHook(() => useNewProject(), { stub })
    act(() => result.current.start("beta"))
    await waitFor(() => expect(posts(stub)).toHaveLength(1))
    expect(posts(stub)[0].body).toEqual({ model: "beta" })
  })
})
