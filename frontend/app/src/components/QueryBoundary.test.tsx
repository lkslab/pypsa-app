import { useQueryClient } from "@tanstack/react-query"
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { projectKeys, useNetworkDetail, useProject } from "@/lib/api/queries"
import { renderApp, stubFetch } from "@/test/query-harness"
import { QueryBoundary } from "./QueryBoundary"

const PATH = "/api/v1/projects/p1"

function Reader() {
  const { data } = useProject("p1")
  return <p>{data ? "loaded" : "pending"}</p>
}

function Crasher(): never {
  throw new Error("render exploded")
}

describe("QueryBoundary", () => {
  it("renders NotFound for a 404 and reports it once", async () => {
    const stub = stubFetch()
    stub.route(PATH, { detail: "gone" }, 404)
    const onNotFound = vi.fn()
    renderApp(
      <QueryBoundary onNotFound={onNotFound}>
        <Reader />
      </QueryBoundary>,
      { stub },
    )
    expect(await screen.findByText("Page not found")).toBeInTheDocument()
    expect(onNotFound).toHaveBeenCalledTimes(1)
  })

  it("shows a 403's message and retry refetches", async () => {
    const stub = stubFetch()
    stub.route(PATH, { detail: "No access" }, 403)
    renderApp(
      <QueryBoundary>
        <Reader />
      </QueryBoundary>,
      { stub },
    )
    expect(await screen.findByText("No access")).toBeInTheDocument()

    stub.route(PATH, { id: "p1", name: "P" }, 200)
    await userEvent.click(screen.getByRole("button", { name: /try again/i }))
    expect(await screen.findByText("loaded")).toBeInTheDocument()
  })

  it("keeps the disclosure for a render crash", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {})
    renderApp(
      <QueryBoundary>
        <Crasher />
      </QueryBoundary>,
    )
    expect(await screen.findByText("This view could not be displayed.")).toBeInTheDocument()
  })

  it("offers a reload of the app when a lazy chunk a rebuild removed throws", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {})
    function StaleChunk(): never {
      throw new Error("Failed to fetch dynamically imported module: /assets/View-0a1b2c3d.js")
    }
    renderApp(
      <QueryBoundary>
        <StaleChunk />
      </QueryBoundary>,
    )
    expect(await screen.findByRole("button", { name: "Reload app" })).toBeInTheDocument()
  })

  it("reloads a read that failed with a non-ApiError", async () => {
    const stub = stubFetch()
    let down = true
    stub.route(PATH, () => {
      if (down) throw new TypeError("Failed to fetch")
      return { id: "p1", name: "P" }
    })
    vi.spyOn(console, "error").mockImplementation(() => {})
    renderApp(
      <QueryBoundary>
        <Reader />
      </QueryBoundary>,
      { stub },
    )
    expect(await screen.findByText("This view could not be displayed.")).toBeInTheDocument()

    down = false
    const before = stub.requests.filter((r) => r.path === PATH).length
    await userEvent.click(screen.getByRole("button", { name: /reload view/i }))
    expect(await screen.findByText("loaded")).toBeInTheDocument()
    expect(stub.requests.filter((r) => r.path === PATH).length).toBeGreaterThan(before)
  })

  it("does not throw when a refetch fails but data is cached", async () => {
    const stub = stubFetch()
    stub.route(PATH, { id: "p1", name: "P" }, 200)
    function Probe() {
      const qc = useQueryClient()
      return (
        <button onClick={() => void qc.refetchQueries({ queryKey: projectKeys.detail("p1") })}>
          refetch
        </button>
      )
    }
    renderApp(
      <QueryBoundary>
        <Reader />
        <Probe />
      </QueryBoundary>,
      { stub },
    )
    expect(await screen.findByText("loaded")).toBeInTheDocument()

    stub.route(PATH, { detail: "down" }, 500)
    await userEvent.click(screen.getByRole("button", { name: "refetch" }))
    await waitFor(() =>
      expect(stub.requests.filter((r) => r.path === PATH).length).toBeGreaterThan(1),
    )
    expect(screen.getByText("loaded")).toBeInTheDocument()
    expect(screen.queryByText("down")).not.toBeInTheDocument()
  })

  it("reaches the boundary when the listing behind a network read fails", async () => {
    const stub = stubFetch()
    stub.route("/api/v1/projects/p1/networks", { detail: "listing down" }, 403)
    function Detail() {
      useNetworkDetail("p1", "networks/a.record")
      return <p>detail</p>
    }
    renderApp(
      <QueryBoundary>
        <Detail />
      </QueryBoundary>,
      { stub },
    )
    expect(await screen.findByText("listing down")).toBeInTheDocument()
  })
})
