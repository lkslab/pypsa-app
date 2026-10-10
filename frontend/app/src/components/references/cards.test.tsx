/**
 * NetworkCard's "From run" row: pending, resolved and errored source-run
 * lookups each render something different, and only the pending case may
 * show the "…" placeholder forever-looking text.
 */
import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { RUN, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { NetworkCard } from "./cards"
import type { NetworkRefEntity } from "./kinds"

let http: FetchStub

const NETWORK: NetworkRefEntity = {
  path: "results/networks/base.record",
  name: "Base network",
  state: "ready",
  origin: "workflow",
  run_id: "r1",
  projectId: "p1",
}

describe("NetworkCard", () => {
  it("shows the placeholder while the source run is still loading", () => {
    http = stubFetch()
    // No route(): the fetch stub replies immediately, so instead queue nothing
    // and assert the very first render, before the query has settled.
    render(<NetworkCard entity={NETWORK} />, { wrapper: wrapper(testQueryClient()) })

    expect(screen.getByText("…")).toBeInTheDocument()
  })

  it("shows the run's configfile once the source run resolves", async () => {
    http = stubFetch()
    http.route("/api/v1/runs/r1", {
      ...RUN,
      id: "r1",
      project_id: "p1",
      status: "COMPLETED",
      configfile: "config/test/config.validator.yaml",
    })
    render(<NetworkCard entity={NETWORK} />, { wrapper: wrapper(testQueryClient()) })

    expect(await screen.findByText("config/test/config.validator.yaml")).toBeInTheDocument()
  })

  it("shows not found instead of a stuck placeholder when the source run lookup errors", async () => {
    http = stubFetch()
    http.route("/api/v1/runs/r1", { detail: "not found" }, 404)
    render(<NetworkCard entity={NETWORK} />, { wrapper: wrapper(testQueryClient()) })

    expect(await screen.findByText("not found")).toBeInTheDocument()
    expect(screen.queryByText("…")).toBeNull()
  })
})
