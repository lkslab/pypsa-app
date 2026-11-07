/**
 * useProjectReports: the request it sends and the key it caches under.
 * createProjectReport: seeds the new report and invalidates on the client it was given.
 */
import { waitFor } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { apiRequests, renderAppHook, stubFetch, testQueryClient } from "@/test/query-harness"
import { projectKeys } from "./projects"
import { createProjectReport, reportKeys, useDeleteReport, useProjectReports } from "./reports"

describe("useProjectReports", () => {
  it("lists the reports filtered to the project and caches them under reportKeys.list", async () => {
    const http = stubFetch()
    http.route("/api/v1/reports/", [])
    const { result, client } = renderAppHook(() => useProjectReports("p1"), { stub: http })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    const request = apiRequests(http)[0]
    expect(request.method).toBe("GET")
    expect(JSON.parse(new URL(request.url).searchParams.get("filter_q")!)).toEqual({
      type: "in",
      field: "project",
      values: ["p1"],
    })
    expect(client.getQueryData(reportKeys.list("p1"))).toEqual([])
  })

  it("does not fetch without a project", async () => {
    const http = stubFetch()
    const { result } = renderAppHook(() => useProjectReports(undefined), { stub: http })
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(result.current.fetchStatus).toBe("idle")
    expect(apiRequests(http)).toHaveLength(0)
  })
})

describe("createProjectReport", () => {
  it("seeds the report and invalidates the lists and the project's contents on the client it received", async () => {
    const http = stubFetch()
    http.route(
      "/api/v1/reports/",
      { id: "r9", name: "New report", project_id: "p1", markdown: "" },
      200,
    )
    const client = testQueryClient()
    const invalidate = vi.spyOn(client, "invalidateQueries")

    const report = await createProjectReport(client, "p1")

    expect(report?.id).toBe("r9")
    expect(http.requests[0].body).toEqual({ name: "New report", project_id: "p1", markdown: "" })
    expect(client.getQueryData(reportKeys.detail("r9"))).toMatchObject({ id: "r9" })
    expect(invalidate).toHaveBeenCalledWith({ queryKey: reportKeys.lists() })
    expect(invalidate).toHaveBeenCalledWith({ queryKey: projectKeys.contents("p1") })
  })
})

describe("useDeleteReport", () => {
  it("resets the report's detail query so an active read refetches", async () => {
    const http = stubFetch()
    http.route("/api/v1/reports/rep1", { message: "Report deleted" }, 200)
    const { result, client } = renderAppHook(() => useDeleteReport(), { stub: http })
    const reset = vi.spyOn(client, "resetQueries")
    result.current.mutate("rep1")
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(reset).toHaveBeenCalledWith({ queryKey: reportKeys.detail("rep1") })
  })
})
