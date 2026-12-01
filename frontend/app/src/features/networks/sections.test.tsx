/** The network tab's Results section gives input figures Open on map and no Add to map. */
import { screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { fixture } from "@/features/charts/compilers/test-fixtures"
import { PROJECT, renderApp, routeProject, stubFetch } from "@/test/query-harness"
import type { NetworkDescriptor } from "./kind"
import { ResultsSection } from "./sections"

vi.mock("echarts", () => ({
  init: vi.fn(() => ({
    setOption: vi.fn(),
    dispose: vi.fn(),
    resize: vi.fn(),
    on: vi.fn(),
    off: vi.fn(),
    getDom: vi.fn(),
  })),
  registerMap: vi.fn(),
}))
vi.mock("@/features/map/MapDialog", () => ({ default: () => null }))

const entity = { projectId: "p1", path: "results/networks/base.record" } as NetworkDescriptor

describe("ResultsSection", () => {
  it("offers Open on map and no Add to map on an input figure", async () => {
    const http = stubFetch()
    routeProject(http, PROJECT)
    const payload = fixture("grid.cells")
    http.route("/api/v1/charts/render", payload)
    http.route("/api/v1/projects/p1/boards/network", {
      scope_kind: "network",
      scope_id: entity.path,
      name: "base",
      version: "v1",
      figures: [
        {
          entry_id: "e1",
          slug: null,
          title: "Grid",
          gist: null,
          origin: "catalogue",
          definition: payload.definition,
        },
      ],
      hidden: [],
      skipped: [],
    })
    renderApp(<ResultsSection entity={entity} />, { stub: http })
    expect(await screen.findByRole("button", { name: "Open on map" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Add to map" })).not.toBeInTheDocument()
  })
})
