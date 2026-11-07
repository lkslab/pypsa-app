/** The overview tab: a skeleton until the jobs and networks lists resolve. */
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
  it("shows a skeleton until the networks list resolves, then the run's meta line", async () => {
    setup({ runOverrides: { status: "COMPLETED" } })
    let release: () => void = () => {}
    const gate = new Promise<void>((resolve) => (release = resolve))
    http.route(`/api/v1/projects/${PROJECT_ID}/networks`, async () => {
      await gate
      return { data: [] }
    })

    await loaded()
    await waitFor(() => expect(document.querySelector('[data-slot="skeleton"]')).not.toBeNull())
    expect(screen.queryByText("pypsa-eur")).not.toBeInTheDocument()

    release()
    expect(await screen.findByText("pypsa-eur")).toBeInTheDocument()
    expect(document.querySelector('[data-slot="skeleton"]')).toBeNull()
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
