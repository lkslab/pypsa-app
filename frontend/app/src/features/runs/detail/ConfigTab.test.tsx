/** The config tab: the snapshot, the deviations lens and the diff against another run. */
import { screen, within } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { RUN } from "@/test/query-harness"
import {
  RUN_ID,
  loaded,
  scratchState,
  setup,
  routeConfig,
  installRunPageLifecycle,
} from "../RunPage.test.fixtures"

// @pierre/diffs highlights via Shiki and virtualizes, neither of which jsdom can
// run, so stand-ins echo the props the config tab wires up.
vi.mock("@pierre/diffs/react", () => ({
  File: ({ file }: { file: { name: string; contents: string } }) => (
    <div data-testid="config-file" data-name={file.name}>
      {file.contents}
    </div>
  ),
  FileDiff: ({ fileDiff }: { fileDiff: { name?: string; prevName?: string } }) => (
    <div data-testid="config-diff">
      <span data-testid="diff-old">{fileDiff.prevName}</span>
      <span data-testid="diff-new">{fileDiff.name}</span>
    </div>
  ),
}))

installRunPageLifecycle()

const OTHER_ID = "22222222-2222-2222-2222-222222222222"

const summary = (over: Partial<typeof RUN> = {}) => ({
  id: OTHER_ID,
  workflow: "pypsa-eur",
  has_config_snapshot: true,
  ...over,
})

const openConfigTab = async () => {
  const { default: userEvent } = await import("@testing-library/user-event")
  await loaded()
  await userEvent.click(screen.getByRole("tab", { name: /config/i }))
  return userEvent
}

describe("RunPage config tab", () => {
  it("defaults to the deviations lens and renders paths, default and current", async () => {
    setup({
      runOverrides: { status: "COMPLETED" },
      config: "run:\n  co2limit: 0",
      deviations: {
        base_sha: "abcdef1234",
        configfile: "config/test.yaml",
        default_config_path: "config/default.yaml",
        deviations: [{ path: "solving.solver.name", default: "glpk", current: "gurobi" }],
      },
    })
    await openConfigTab()

    // The deviation, not the raw file, is what shows by default.
    expect(await screen.findByText("solving.solver.name")).toBeInTheDocument()
    expect(screen.getByText('"glpk"')).toBeInTheDocument()
    expect(screen.getByText('"gurobi"')).toBeInTheDocument()
    expect(screen.queryByTestId("config-file")).not.toBeInTheDocument()

    // The toggle lives in the Config toolbar, Deviations pressed by default.
    const toggle = screen.getByRole("group", { name: "Config view" })
    expect(within(toggle).getByRole("button", { name: "Deviations" })).toHaveAttribute(
      "data-pressed",
    )
    expect(within(toggle).getByRole("button", { name: "Raw" })).not.toHaveAttribute("data-pressed")
  })

  it("switches to the raw snapshot on the Raw lens, and the choice survives leaving for Execution and back", async () => {
    setup({
      runOverrides: { status: "COMPLETED" },
      config: "run:\n  co2limit: 0",
      deviations: {
        base_sha: "abcdef1234",
        configfile: "config/test.yaml",
        default_config_path: "config/default.yaml",
        deviations: [],
      },
    })
    const userEvent = await openConfigTab()

    expect(await screen.findByText("No deviations")).toBeInTheDocument()
    expect(screen.getByText("This run uses the stock defaults.")).toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: /raw/i }))
    expect(await screen.findByTestId("config-file")).toHaveTextContent("co2limit")

    await userEvent.click(screen.getByRole("tab", { name: /execution/i }))
    await userEvent.click(screen.getByRole("tab", { name: /config/i }))

    expect(await screen.findByTestId("config-file")).toHaveTextContent("co2limit")
    expect(screen.getByRole("button", { name: "Raw" })).toHaveAttribute("data-pressed")
    // The tab's own state, not just the rendered lens, holds the choice.
    expect(scratchState()).toMatchObject({ config: { lens: "raw" } })
  })

  it("falls back to the raw view with the lens hidden when deviations 404", async () => {
    // The default deviations answer is 404.
    setup({
      runOverrides: { status: "COMPLETED" },
      config: "run:\n  co2limit: 0",
    })
    await openConfigTab()

    expect(await screen.findByTestId("config-file")).toHaveTextContent("co2limit")
    // The lens toggle is absent, so there is no Deviations control to click.
    expect(screen.queryByRole("button", { name: /deviations/i })).not.toBeInTheDocument()
  })

  it("shows the boundary error with a retry when the snapshot read fails", async () => {
    setup({
      runOverrides: { status: "COMPLETED" },
      config: { status: 500, detail: "Snapshot store is down" },
    })
    const userEvent = await openConfigTab()

    expect(await screen.findByText("Snapshot store is down")).toBeInTheDocument()
    expect(screen.queryByText("No config snapshot")).not.toBeInTheDocument()

    routeConfig(RUN_ID, "run:\n  co2limit: 0")
    await userEvent.click(screen.getByRole("button", { name: /^retry$/i }))
    expect(await screen.findByTestId("config-file")).toHaveTextContent("co2limit")
  })

  it("shows the empty state for a run without a snapshot", async () => {
    setup({ runOverrides: { status: "COMPLETED" } })
    await openConfigTab()

    expect(await screen.findByText(/no config snapshot/i)).toBeInTheDocument()
    expect(screen.queryByTestId("config-file")).not.toBeInTheDocument()
  })

  it("diffs against another snapshotted run", async () => {
    setup({
      config: "run:\n  co2limit: 0",
      otherConfigs: { [OTHER_ID]: "run:\n  co2limit: 100" },
      runOverrides: { status: "COMPLETED" },
      runsList: [
        summary({ id: RUN_ID }), // the current run, never offered against itself
        summary({ id: OTHER_ID }), // a candidate
        summary({ id: "33333333-3333-3333-3333-333333333333", has_config_snapshot: false }),
        summary({ id: "44444444-4444-4444-4444-444444444444" }), // another candidate
      ],
    })
    const userEvent = await openConfigTab()

    // Every other snapshotted run of the project is offered, the current run
    // and the one without a snapshot are not.
    await userEvent.click(await screen.findByRole("combobox", { name: "Compare with another run" }))
    const options = await screen.findAllByRole("option")
    expect(options).toHaveLength(2)
    await userEvent.click(screen.getByRole("option", { name: /22222222/ }))

    const diff = await screen.findByTestId("config-diff")
    expect(diff).toBeInTheDocument()
    // The diff carries both runs, the compared one as the old side and this one as new.
    expect(screen.getByTestId("diff-old")).toHaveTextContent("22222222")
    expect(screen.getByTestId("diff-new")).toHaveTextContent("11111111")
  })

  it("hides the toggle once a compare run is selected, and restores it when compare clears", async () => {
    setup({
      config: "run:\n  co2limit: 0",
      otherConfigs: { [OTHER_ID]: "run:\n  co2limit: 100" },
      deviations: {
        base_sha: "abcdef1234",
        configfile: "config/test.yaml",
        default_config_path: "config/default.yaml",
        deviations: [],
      },
      runOverrides: { status: "COMPLETED" },
      runsList: [summary({ id: RUN_ID }), summary({ id: OTHER_ID })],
    })
    const userEvent = await openConfigTab()

    expect(screen.getByRole("button", { name: "Deviations" })).toBeInTheDocument()

    await userEvent.click(await screen.findByRole("combobox", { name: "Compare with another run" }))
    await userEvent.click(await screen.findByRole("option", { name: /22222222/ }))

    expect(await screen.findByTestId("config-diff")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Deviations" })).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: /single file/i }))
    expect(await screen.findByRole("button", { name: "Deviations" })).toBeInTheDocument()
  })

  it("keeps Single file reachable when the compared run 404s and is not in the runs list", async () => {
    setup({
      config: "run:\n  co2limit: 0",
      runOverrides: { status: "COMPLETED" },
      // A deleted or snapshot-less run is never listed as snapshotted.
      runsList: [summary({ id: RUN_ID })],
      // The compare choice persists in the tab's scratch state, so a stale id can outlive its run.
      scratch: { config: { compareId: OTHER_ID } },
    })
    routeConfig(OTHER_ID, { status: 404, detail: "gone" })
    const userEvent = await openConfigTab()

    expect(await screen.findByText(/compared run has no config snapshot/i)).toBeInTheDocument()
    expect(screen.queryByText("No config snapshot")).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: /single file/i }))
    expect(await screen.findByTestId("config-file")).toHaveTextContent("co2limit")
    expect(screen.queryByText(/compared run has no config snapshot/i)).not.toBeInTheDocument()
  })
})
