/**
 * The chip resolves its status from the polled active-run list first and the
 * one-shot run fetch only when the run has left that list.
 */
import type { QueryClient } from "@tanstack/react-query"
import { render, screen, waitFor } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import { LIST_META, RUN, stubFetch, testQueryClient, wrapper } from "@/test/query-harness"
import { RUN_STATUS_LABEL } from "@/lib/run-status"
import { RunChip } from "./RunChip"

const RUN_ID = "22222222-2222-2222-2222-222222222222"

afterEach(() => vi.unstubAllGlobals())

function renderChip(client: QueryClient = testQueryClient()) {
  return render(<RunChip runId={RUN_ID} name="cfg.yaml" />, { wrapper: wrapper(client) })
}

describe("RunChip", () => {
  it("links to the run's in-project path and shows the name", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/runs/", { data: [], meta: LIST_META })
    fetch.route(`/api/v1/runs/${RUN_ID}`, { ...RUN, id: RUN_ID, status: "COMPLETED", project_id: "p1" })
    renderChip()

    const link = await screen.findByRole("link")
    expect(link).toHaveAttribute("href", `/projects/p1/runs/${RUN_ID}`)
    expect(screen.getByText("cfg.yaml")).toBeInTheDocument()
  })

  it("renders as a plain span with no link while the project id is unknown", async () => {
    const { project_id: _dropped, ...runWithoutProject } = RUN
    const fetch = stubFetch()
    fetch.route("/api/v1/runs/", { data: [], meta: LIST_META })
    // The run resolves with no project_id, so the chip never learns the project.
    // An explicit status opts this fixture out of the schema check, since it is
    // deliberately incomplete.
    fetch.route(`/api/v1/runs/${RUN_ID}`, { ...runWithoutProject, id: RUN_ID, status: "COMPLETED" }, 200)
    renderChip()

    expect(screen.getByText("cfg.yaml")).toBeInTheDocument()
    await waitFor(() => expect(screen.getAllByText(RUN_STATUS_LABEL.COMPLETED).length).toBeGreaterThan(0))
    expect(screen.queryByRole("link")).not.toBeInTheDocument()
  })

  it("reads status and project id from the active summaries when present", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/runs/", {
      data: [{ ...RUN, id: RUN_ID, status: "RUNNING", project_id: "p1" }],
      meta: LIST_META,
    })
    // The shell keeps this list warm, so it is already cached when a chip mounts.
    const client = testQueryClient()
    client.setQueryData(
      ["runs", { limit: 50, sort_by: "created_at", sort_dir: "desc" }],
      { data: [{ id: RUN_ID, status: "RUNNING", project_id: "p1" }], meta: {} },
    )
    renderChip(client)

    await waitFor(() => expect(screen.getByRole("link").textContent).toContain("Running"))
    expect(screen.getByRole("link")).toHaveAttribute("href", `/projects/p1/runs/${RUN_ID}`)
    // The active list already carried it, so no per-run fetch went out.
    expect(fetch.requests.some((r) => r.path === `/api/v1/runs/${RUN_ID}`)).toBe(false)
  })

  it("falls back to the run query when absent from the active list", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/runs/", { data: [], meta: LIST_META })
    fetch.route(`/api/v1/runs/${RUN_ID}`, { ...RUN, id: RUN_ID, status: "FAILED", project_id: "p1" })
    renderChip()

    await waitFor(() => expect(screen.getByRole("link").textContent).toContain("Failed"))
    expect(screen.getByRole("link")).toHaveAttribute("href", `/projects/p1/runs/${RUN_ID}`)
  })
})
