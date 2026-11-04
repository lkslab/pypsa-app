/**
 * NetworkCard's "From run" row: pending, resolved and errored source-run
 * lookups each render something different, and only the pending case may
 * show the "…" placeholder forever-looking text.
 */
import { screen } from "@testing-library/react"
import { beforeEach, describe, expect, it } from "vitest"
import { RUN, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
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
  beforeEach(() => {
    http = stubFetch()
    // The card reads the listing and the record detail; the detail is not
    // what these tests look at, so it answers "no such record".
    http.route("/api/v1/projects/p1/networks", { data: [] })
    http.route("/api/v1/projects/p1/networks/detail", { detail: "not found" }, 404)
  })

  it("shows the placeholder while the source run is still loading", () => {
    // Routed, but asserted on the very first render, before the query has settled.
    http.route("/api/v1/runs/r1", { ...RUN, id: "r1", project_id: "p1" })
    renderApp(<NetworkCard entity={NETWORK} />, { stub: http })

    expect(screen.getByText("…")).toBeInTheDocument()
  })

  it("shows the run's configfile once the source run resolves", async () => {
    http.route("/api/v1/runs/r1", {
      ...RUN,
      id: "r1",
      project_id: "p1",
      status: "COMPLETED",
      configfile: "config/test/config.validator.yaml",
    })
    renderApp(<NetworkCard entity={NETWORK} />, { stub: http })

    expect(await screen.findByText("config/test/config.validator.yaml")).toBeInTheDocument()
  })

  it("shows not found instead of a stuck placeholder when the source run lookup errors", async () => {
    http.route("/api/v1/runs/r1", { detail: "not found" }, 404)
    renderApp(<NetworkCard entity={NETWORK} />, { stub: http })

    expect(await screen.findByText("not found")).toBeInTheDocument()
    expect(screen.queryByText("…")).toBeNull()
  })
})
