/** The outputs tab: the networks a run produced and the project workdir tree. */
import { screen, waitFor } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import {
  RUN_ID,
  PROJECT_ID,
  http,
  loaded,
  setup,
  installRunPageLifecycle,
} from "../RunPage.test.fixtures"

installRunPageLifecycle()

describe("RunPage outputs tab", () => {
  it("lists the networks this run produced, and the project workdir tree", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({ runOverrides: { status: "COMPLETED" } })
    http.route(`/api/v1/projects/${PROJECT_ID}/networks`, {
      data: [
        {
          path: "results/networks/base.record",
          name: "Base",
          state: "ready",
          origin: "workflow",
          run_id: RUN_ID,
          version: "v1",
        },
        {
          path: "networks/other.record",
          name: "Other",
          state: "ready",
          origin: "upload",
          version: "v1",
        },
      ],
    })
    // The workdir root is fetched when the outputs section mounts.
    http.route(`/api/v1/projects/${PROJECT_ID}/workdir`, {
      path: "",
      entries: [{ name: "base.nc", path: "base.nc", kind: "file", size: 2048, state: "present" }],
      stale: false,
    })

    await loaded()
    await userEvent.click(screen.getByRole("tab", { name: /outputs/i }))

    expect(await screen.findByText("Networks from this run")).toBeInTheDocument()
    expect(await screen.findByText("Base")).toBeInTheDocument()
    expect(screen.queryByText("Other")).not.toBeInTheDocument()
    // The produced file shows in the tree with a download, and no promote step.
    expect(await screen.findByText("base.nc")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: /actions for base\.nc/i }))
    expect(await screen.findByRole("menuitem", { name: /download/i })).toBeInTheDocument()
    expect(screen.queryByRole("menuitem", { name: /promote to network/i })).not.toBeInTheDocument()
    // The tree mounted at the workdir root, not at some remembered directory.
    const workdirCalls = http.requests.filter(
      (r) => r.path === `/api/v1/projects/${PROJECT_ID}/workdir`,
    )
    expect(workdirCalls.length).toBeGreaterThan(0)
    expect(workdirCalls.every((r) => (new URL(r.url).searchParams.get("path") ?? "") === "")).toBe(
      true,
    )
  })

  it("shows no networks section for a run that produced none", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({ runOverrides: { status: "COMPLETED" } })
    http.route(`/api/v1/projects/${PROJECT_ID}/networks`, { data: [] })
    http.route(`/api/v1/projects/${PROJECT_ID}/workdir`, { path: "", entries: [], stale: false })

    await loaded()
    await userEvent.click(screen.getByRole("tab", { name: /outputs/i }))

    await screen.findByText("Workdir files")
    expect(screen.queryByText("Networks from this run")).not.toBeInTheDocument()
  })

  it("shows a skeleton until the network list resolves", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({ runOverrides: { status: "COMPLETED" } })
    let release: () => void = () => {}
    const gate = new Promise<void>((resolve) => (release = resolve))
    http.route(`/api/v1/projects/${PROJECT_ID}/networks`, async () => {
      await gate
      return { data: [] }
    })

    await loaded()
    await userEvent.click(screen.getByRole("tab", { name: /outputs/i }))

    await waitFor(() => expect(document.querySelector('[data-slot="skeleton"]')).not.toBeNull())
    expect(screen.queryByText("Workdir files")).not.toBeInTheDocument()
    release()
    expect(await screen.findByText("Workdir files")).toBeInTheDocument()
  })
})
