/**
 * The chip resolves its status from the polled active-run list first and the
 * one-shot run fetch only when the run has left that list.
 */
import type { QueryClient } from "@tanstack/react-query"
import { screen, waitFor } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import {
  LIST_META,
  RUN,
  apiRequests,
  renderApp,
  stubFetch,
  testQueryClient,
  type FetchStub,
} from "@/test/query-harness"
import { RunChip } from "./RunChip"

const RUN_ID = "22222222-2222-2222-2222-222222222222"

afterEach(() => vi.unstubAllGlobals())

function renderChip(stub: FetchStub, client: QueryClient = testQueryClient()) {
  return renderApp(<RunChip runId={RUN_ID} name="cfg.yaml" />, { stub, client })
}

describe("RunChip", () => {
  it("links to the run's in-project path and shows the name", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/runs/", { data: [], meta: LIST_META })
    fetch.route(`/api/v1/runs/${RUN_ID}`, {
      ...RUN,
      id: RUN_ID,
      status: "COMPLETED",
      project_id: "p1",
    })
    renderChip(fetch)

    const link = await screen.findByRole("link")
    expect(link).toHaveAttribute("href", `/projects/p1/runs/${RUN_ID}`)
    expect(screen.getByText("cfg.yaml")).toBeInTheDocument()
  })

  it("renders as a plain span with no link before the project id is known, then upgrades", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/runs/", { data: [], meta: LIST_META })
    fetch.route(`/api/v1/runs/${RUN_ID}`, {
      ...RUN,
      id: RUN_ID,
      status: "COMPLETED",
      project_id: "p1",
    })
    renderChip(fetch)

    // Neither query has resolved yet, so there is nowhere to link to.
    expect(screen.getByText("cfg.yaml")).toBeInTheDocument()
    expect(screen.queryByRole("link")).not.toBeInTheDocument()

    expect(await screen.findByRole("link")).toHaveAttribute("href", `/projects/p1/runs/${RUN_ID}`)
  })

  it("reads status and project id from the active summaries when present", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/runs/", {
      data: [{ ...RUN, id: RUN_ID, status: "RUNNING", project_id: "p1" }],
      meta: LIST_META,
    })
    // The shell keeps this list warm, so it is already cached when a chip mounts.
    const client = testQueryClient()
    client.setQueryData(["runs", { limit: 50, sort_by: "created_at", sort_dir: "desc" }], {
      data: [{ id: RUN_ID, status: "RUNNING", project_id: "p1" }],
      meta: {},
    })
    renderChip(fetch, client)

    await waitFor(() => expect(screen.getByRole("link").textContent).toContain("Running"))
    expect(screen.getByRole("link")).toHaveAttribute("href", `/projects/p1/runs/${RUN_ID}`)
    // The active list already carried it, so no per-run fetch went out.
    expect(apiRequests(fetch).some((r) => r.path === `/api/v1/runs/${RUN_ID}`)).toBe(false)
  })

  it("falls back to the run query when absent from the active list", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/runs/", { data: [], meta: LIST_META })
    fetch.route(`/api/v1/runs/${RUN_ID}`, {
      ...RUN,
      id: RUN_ID,
      status: "FAILED",
      project_id: "p1",
    })
    renderChip(fetch)

    await waitFor(() => expect(screen.getByRole("link").textContent).toContain("Failed"))
    expect(screen.getByRole("link")).toHaveAttribute("href", `/projects/p1/runs/${RUN_ID}`)
  })

  it("shows the exit code for a failed run", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/runs/", { data: [], meta: LIST_META })
    fetch.route(`/api/v1/runs/${RUN_ID}`, {
      ...RUN,
      id: RUN_ID,
      status: "FAILED",
      project_id: "p1",
      exit_code: 1,
    })
    renderChip(fetch)

    await waitFor(() => expect(screen.getByRole("link").textContent).toContain("Failed · exit 1"))
  })

  it("shows no exit code for a completed run", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/runs/", { data: [], meta: LIST_META })
    fetch.route(`/api/v1/runs/${RUN_ID}`, {
      ...RUN,
      id: RUN_ID,
      status: "COMPLETED",
      project_id: "p1",
    })
    renderChip(fetch)

    const link = await screen.findByRole("link")
    await waitFor(() => expect(link.textContent).toContain("Completed"))
    expect(link.textContent).not.toContain("exit")
  })

  it("shows the formatted duration when started_at and completed_at are set", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/runs/", { data: [], meta: LIST_META })
    fetch.route(`/api/v1/runs/${RUN_ID}`, {
      ...RUN,
      id: RUN_ID,
      status: "COMPLETED",
      project_id: "p1",
      started_at: "2026-01-01T00:00:00Z",
      completed_at: "2026-01-01T00:01:00Z",
    })
    renderChip(fetch)

    const link = await screen.findByRole("link")
    await waitFor(() => expect(link.textContent).toContain("1m"))
    // The label span and the duration span, both muted.
    expect(link.querySelectorAll(".text-muted-foreground")).toHaveLength(2)
  })

  it("shows no duration when started_at is null", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/runs/", { data: [], meta: LIST_META })
    fetch.route(`/api/v1/runs/${RUN_ID}`, {
      ...RUN,
      id: RUN_ID,
      status: "COMPLETED",
      project_id: "p1",
      started_at: null,
    })
    renderChip(fetch)

    const link = await screen.findByRole("link")
    await waitFor(() => expect(link.textContent).toContain("Completed"))
    // Only the label span, no duration span.
    expect(link.querySelectorAll(".text-muted-foreground")).toHaveLength(1)
  })
})
