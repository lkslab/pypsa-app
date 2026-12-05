/** The admin runs list: a run row, the status facet's filter_q, and the admin delete confirm. */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import {
  apiRequests,
  LIST_META,
  RUN,
  renderApp,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import type { RunSummary } from "@/lib/api/types"
import { useDialogStore } from "@/stores/dialogs"
import { RunsTab } from "./RunsTab"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  useDialogStore.getState().close()
})

const run = {
  ...RUN,
  id: "r1",
  project_id: "p1",
  workflow: "pypsa-eur",
  status: "COMPLETED" as const,
  backend: { id: "b1", name: "cluster", is_active: true },
}

const setup = (rows: RunSummary[] = [run], route = "/") => {
  http.route("/api/v1/admin/runs", { data: rows, meta: { ...LIST_META, total: rows.length } })
  http.route("/api/v1/admin/backends", [])
  renderApp(<RunsTab />, { stub: http, route })
}

const lastRunsUrl = () =>
  new URL(
    apiRequests(http)
      .filter((r) => r.path === "/api/v1/admin/runs")
      .at(-1)!.url,
  )

describe("RunsTab", () => {
  it("lists a run's workflow and backend", async () => {
    setup()
    expect(await screen.findByText("pypsa-eur")).toBeInTheDocument()
    expect(screen.getByText("cluster")).toBeInTheDocument()
  })

  it("sends a filter_q naming the status when the status facet is selected", async () => {
    setup()
    await screen.findByText("pypsa-eur")
    await userEvent.click(screen.getAllByRole("button", { name: /status/i })[0])
    await userEvent.click(await screen.findByText("Failed"))

    await waitFor(() => {
      const filterQ = lastRunsUrl().searchParams.get("filter_q")
      expect(filterQ).toBeTruthy()
      expect(filterQ).toContain("status")
      expect(filterQ).toContain("FAILED")
    })
  })

  it("raises the admin delete confirm instead of deleting outright", async () => {
    setup()
    await screen.findByText("pypsa-eur")
    await userEvent.click(screen.getByRole("button", { name: "Delete run" }))

    expect(useDialogStore.getState().open).toEqual({
      kind: "delete-run",
      id: "r1",
      label: "pypsa-eur",
      admin: true,
    })
    expect(apiRequests(http).some((r) => r.method === "DELETE")).toBe(false)
  })

  it("offers to clear filters when q matches nothing", async () => {
    setup([], "/?q=zzz")
    expect(await screen.findByText("No runs match this filter.")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Clear filters" })).toBeInTheDocument()
  })

  it("renders the cost column and sorts by cost on a header click", async () => {
    setup([
      { ...run, cost: { amount: 2_500_000, currency: "EUR", unpriced: [] } },
      { ...run, id: "r2", workflow: "other", cost: { amount: 0, currency: "EUR", unpriced: [] } },
    ])
    expect(await screen.findByText("2.50 EUR")).toBeInTheDocument()
    expect(screen.getByText("–")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: /cost/i }))
    await waitFor(() => expect(lastRunsUrl().searchParams.get("sort_by")).toBe("cost"))
  })
})
