/** The overview tab: a skeleton until the jobs list resolves. */
import { screen, waitFor } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import {
  PROJECT_ID,
  RUN_ID,
  http,
  loaded,
  setup,
  installRunPageLifecycle,
} from "../RunPage.test.fixtures"

installRunPageLifecycle()

describe("RunPage overview tab", () => {
  it("no longer lists the run's networks", async () => {
    setup({ runOverrides: { status: "COMPLETED" } })
    http.route(`/api/v1/projects/${PROJECT_ID}/networks`, {
      data: [
        {
          path: "results/base.record",
          name: "Base",
          state: "ready",
          origin: "workflow",
          run_id: RUN_ID,
          version: "v1",
        },
      ],
    })
    await loaded()
    expect(await screen.findByText("pypsa-eur")).toBeInTheDocument()
    expect(screen.queryByText("Networks from this run")).not.toBeInTheDocument()
    expect(screen.queryByText("Base")).not.toBeInTheDocument()
  })

  it("shows a skeleton until the jobs list resolves", async () => {
    setup({ runOverrides: { status: "COMPLETED" } })
    let release: () => void = () => {}
    const gate = new Promise<void>((resolve) => (release = resolve))
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, async () => {
      await gate
      return { jobs: [], rules: [], rulegraph: null }
    })

    await loaded()
    await waitFor(() => expect(document.querySelector('[data-slot="skeleton"]')).not.toBeNull())
    expect(screen.queryByText("pypsa-eur")).not.toBeInTheDocument()

    release()
    expect(await screen.findByText("pypsa-eur")).toBeInTheDocument()
    expect(document.querySelector('[data-slot="skeleton"]')).toBeNull()
  })

  it("says nothing to do for an up-to-date run", async () => {
    setup({
      runOverrides: {
        status: "COMPLETED",
        work: { up_to_date: true, jobs_computed: 0, cache_hits: 0 },
      },
    })
    await loaded()
    expect(await screen.findByText("Nothing to do: all targets up to date")).toBeInTheDocument()
  })

  it("counts computed jobs and cache hits", async () => {
    setup({
      runOverrides: {
        status: "COMPLETED",
        work: { up_to_date: false, jobs_computed: 3, cache_hits: 2 },
      },
    })
    await loaded()
    expect(await screen.findByText("3 computed, 2 from cache")).toBeInTheDocument()
    expect(screen.queryByText(/Nothing to do/)).not.toBeInTheDocument()
  })

  it("shows the unpublished badge only for published false", async () => {
    setup({ runOverrides: { status: "COMPLETED", published: false } })
    await loaded()
    expect(await screen.findByText("outputs not yet published")).toBeInTheDocument()
  })

  it.each([true, null, undefined])("hides the unpublished badge for published %s", async (v) => {
    setup({ runOverrides: { status: "COMPLETED", published: v } })
    await loaded()
    await screen.findByText("pypsa-eur")
    expect(screen.queryByText("outputs not yet published")).not.toBeInTheDocument()
  })
})
