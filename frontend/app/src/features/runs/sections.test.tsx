/** The Inputs section reads its board once more when the run settles, after polling stops. */
import { fireEvent, screen, waitFor } from "@testing-library/react"
import { useState } from "react"
import { describe, expect, it } from "vitest"
import { boardKeys } from "@/lib/api/queries"
import {
  recordInvalidations,
  renderApp,
  routeAuth,
  routeProject,
  stubFetch,
} from "@/test/query-harness"
import { PROJECT, PROJECT_ID, RUN_ID, run } from "./RunPage.test.fixtures"
import { CompareSection, InputsSection } from "./sections"

function Harness() {
  const [status, setStatus] = useState<"RUNNING" | "COMPLETED">("RUNNING")
  return (
    <>
      <button type="button" onClick={() => setStatus("COMPLETED")}>
        settle
      </button>
      <InputsSection entity={run({ status })} />
    </>
  )
}

describe("InputsSection", () => {
  it("invalidates the run board when the run turns terminal, not before", async () => {
    const http = stubFetch()
    routeAuth(http)
    routeProject(http, PROJECT)
    http.route(`/api/v1/projects/${PROJECT_ID}/boards/run`, () => ({
      scope_kind: "run",
      scope_id: RUN_ID,
      name: "run",
      version: "v1",
      figures: [],
      hidden: [],
      skipped: [],
    }))
    const { client } = renderApp(<Harness />, { stub: http })
    const seen = recordInvalidations(client)
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board(PROJECT_ID, "run", RUN_ID, null))).toBeDefined(),
    )
    expect(seen).toEqual([])
    fireEvent.click(screen.getByText("settle"))
    await waitFor(() => expect(seen).toContainEqual(boardKeys.all(PROJECT_ID)))
  })
})

describe("CompareSection", () => {
  it("invalidates the boards when the run turns terminal", async () => {
    const http = stubFetch()
    routeAuth(http)
    routeProject(http, PROJECT)
    http.route(`/api/v1/projects/${PROJECT_ID}/boards/compare`, () => ({
      scope_kind: "compare",
      scope_id: RUN_ID,
      name: "run",
      version: "v1",
      figures: [],
      hidden: [],
      skipped: [],
    }))
    const { client } = renderApp(<CompareHarness />, { stub: http })
    await waitFor(() =>
      expect(
        client.getQueryData(boardKeys.board(PROJECT_ID, "compare", RUN_ID, null)),
      ).toBeDefined(),
    )
    const before = http.requests.filter((r) => r.path.endsWith("/boards/compare")).length
    fireEvent.click(screen.getByRole("button", { name: "settle" }))
    await waitFor(() =>
      expect(
        http.requests.filter((r) => r.path.endsWith("/boards/compare")).length,
      ).toBeGreaterThan(before),
    )
  })
})

function CompareHarness() {
  const [status, setStatus] = useState<"RUNNING" | "COMPLETED">("RUNNING")
  return (
    <>
      <button type="button" onClick={() => setStatus("COMPLETED")}>
        settle
      </button>
      <CompareSection entity={run({ status })} />
    </>
  )
}
