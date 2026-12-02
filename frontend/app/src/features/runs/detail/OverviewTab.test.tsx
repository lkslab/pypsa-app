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
})
