import { describe, expect, it } from "vitest"
import { apiRequests, renderApp, stubFetch } from "@/test/query-harness"
import { RunStatusGlyph } from "./RunStatusGlyph"

describe("RunStatusGlyph", () => {
  it("renders nothing, and does not throw, for a failed run query", async () => {
    const http = stubFetch()
    http.route("/api/v1/runs/r1", { detail: "boom" }, 500)
    const { container } = renderApp(<RunStatusGlyph desc={{ runId: "r1" }} />, { stub: http })
    await new Promise((r) => setTimeout(r, 50))
    expect(apiRequests(http).some((r) => r.path === "/api/v1/runs/r1")).toBe(true)
    expect(container).toBeEmptyDOMElement()
  })
})
