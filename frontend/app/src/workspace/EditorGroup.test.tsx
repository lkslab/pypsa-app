/**
 * The group's own wiring: the tab context menu reaches the store (Close through
 * the close guard) and a pointer press anywhere inside focuses the group.
 */
import { fireEvent, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { EMPTY_CONTENTS, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { useDialogStore } from "@/stores/dialogs"
import { EditorGroup } from "./EditorGroup"
import { markUnseen, resetAttention } from "./attention"
import { markDirty } from "./close"
import { groupsOf, useTabStore } from "./store"
import type { TabEntry } from "./types"

vi.mock("@/features/networks/NetworkTab", () => ({ default: () => <p>network pane</p> }))
const pane = vi.hoisted(() => ({ reads: false }))
vi.mock("@/features/reports/ReportTab", async () => {
  const { useProjectContents } = await import("@/lib/api/queries")
  // The pane's own read, off unless a test turns it on.
  const Reads = () => {
    useProjectContents("A")
    return null
  }
  return {
    default: () => (
      <>
        {pane.reads && <Reads />}
        <p>report pane</p>
      </>
    ),
  }
})
vi.mock("@/features/runs/RunPage", () => ({ default: () => <p>run pane</p> }))

const entry = (reportId: string): TabEntry => ({
  key: `report:${reportId}`,
  desc: { kind: "report", reportId, projectId: "A" },
  state: { fields: {}, scratch: {} },
})
const [R1, R2, R3] = [entry("r1"), entry("r2"), entry("r3")]

const seed = (
  groups: { id: string; entries: TabEntry[]; activeKey: string | null }[],
  focusedGroupId = "g1",
) => useTabStore.setState({ projects: { A: { groups, focusedGroupId } }, activeProjectId: "A" })

const groups = () => groupsOf(useTabStore.getState())
const keysOf = (id: string) =>
  groups()
    .find((g) => g.id === id)
    ?.entries.map((e) => e.key)

function renderGroup() {
  const group = groups().find((g) => g.id === "g1")!
  return renderApp(<EditorGroup group={group} />, { stub: http })
}

async function pick(tabIndex: number, item: string) {
  fireEvent.contextMenu(screen.getAllByRole("tab")[tabIndex]!)
  fireEvent.click(await screen.findByRole("menuitem", { name: item }))
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  // Owned by the tab's own project unless a test says otherwise.
  for (const id of ["r1", "r2", "r3"])
    http.route(`/api/v1/reports/${id}`, () => ({ id, name: "R", project_id: "A" }))
  useTabStore.setState(useTabStore.getInitialState())
  useDialogStore.setState({ open: null })
  pane.reads = false
  resetAttention()
})

describe("EditorGroup", () => {
  it("renders the active tab's pane from its kind", async () => {
    seed([{ id: "g1", entries: [R1], activeKey: R1.key }])
    renderGroup()
    expect(await screen.findByText("report pane")).toBeTruthy()
  })

  it("isolates the pane content below the drop root", async () => {
    seed([{ id: "g1", entries: [R1], activeKey: R1.key }])
    renderGroup()
    const pane = (await screen.findByText("report pane")).closest(".isolate")
    expect(pane).not.toBeNull()
    expect(pane!.parentElement?.hasAttribute("data-content-drop")).toBe(true)
  })

  it("glows a tab with an unseen section and shows one named dot per section", async () => {
    const net: TabEntry = {
      key: "network:n1",
      desc: { kind: "network", path: "n1", projectId: "A" },
      state: { fields: {}, scratch: {} },
    }
    seed([{ id: "g1", entries: [R1, net], activeKey: R1.key }])
    http.route("/api/v1/projects/A/networks", { data: [] })
    markUnseen(net.key, "results")
    renderGroup()
    const [plain, flagged] = screen.getAllByRole("tab")
    expect(flagged).toHaveClass("shadow-tab-unseen")
    expect(flagged).not.toHaveClass("text-warning")
    expect(flagged).not.toHaveClass("shadow-tab-active")
    expect(
      within(flagged!)
        .getAllByRole("status")
        .map((n) => n.textContent),
    ).toEqual(["New results"])
    expect(plain).not.toHaveClass("shadow-tab-unseen")
    expect(within(plain!).queryByRole("status")).toBeNull()
  })

  it("glows a flagged tab even when it is the active focused one", async () => {
    const net: TabEntry = {
      key: "network:n1",
      desc: { kind: "network", path: "n1", projectId: "A" },
      state: { fields: {}, scratch: {} },
    }
    seed([{ id: "g1", entries: [R1, net], activeKey: net.key }])
    http.route("/api/v1/projects/A/networks", { data: [] })
    markUnseen(net.key, "results")
    renderGroup()
    const flagged = screen.getAllByRole("tab")[1]
    expect(flagged).toHaveClass("shadow-tab-unseen")
    expect(flagged).not.toHaveClass("shadow-tab-active")
  })

  it("Close closes a clean tab", async () => {
    seed([{ id: "g1", entries: [R1, R2], activeKey: R1.key }])
    renderGroup()
    await pick(1, "Close")
    await waitFor(() => expect(keysOf("g1")).toEqual([R1.key]))
  })

  it.each([
    ["Enter", "{Enter}"],
    ["Space", " "],
  ])("%s on a tab's Close button closes the tab", async (_name, key) => {
    seed([{ id: "g1", entries: [R1, R2], activeKey: R1.key }])
    renderGroup()
    within(screen.getAllByRole("tab")[1]!).getByRole("button", { name: "Close tab" }).focus()
    await userEvent.keyboard(key)
    await waitFor(() => expect(keysOf("g1")).toEqual([R1.key]))
    expect(groups()[0]!.activeKey).toBe(R1.key)
  })

  it("Close on a dirty tab raises the discard dialog and keeps the tab", async () => {
    seed([{ id: "g1", entries: [R1, R2], activeKey: R1.key }])
    markDirty(R2.key)
    renderGroup()
    await pick(1, "Close")
    await waitFor(() =>
      expect(useDialogStore.getState().open).toMatchObject({
        kind: "discard-tab",
        mode: "close",
        tabs: [{ key: R2.key }],
      }),
    )
    expect(keysOf("g1")).toEqual([R1.key, R2.key])
  })

  it("Close Others keeps only the chosen tab", async () => {
    seed([{ id: "g1", entries: [R1, R2, R3], activeKey: R1.key }])
    renderGroup()
    await pick(1, "Close Others")
    await waitFor(() => expect(keysOf("g1")).toEqual([R2.key]))
  })

  it("Split Right clones the tab into a new group", async () => {
    seed([{ id: "g1", entries: [R1, R2], activeKey: R1.key }])
    renderGroup()
    await pick(1, "Split Right")
    await waitFor(() => expect(groups()).toHaveLength(2))
    expect(keysOf("g1")).toEqual([R1.key, R2.key])
    expect(groups()[1]!.entries.map((e) => e.key)).toEqual([R2.key])
  })

  it("Move to Other Group sends the tab to the other group", async () => {
    seed([
      { id: "g1", entries: [R1, R2], activeKey: R1.key },
      { id: "g2", entries: [R3], activeKey: R3.key },
    ])
    renderGroup()
    await pick(1, "Move to Other Group")
    await waitFor(() => expect(keysOf("g2")).toContain(R2.key))
    expect(keysOf("g1")).toEqual([R1.key])
  })

  it("focuses the group on a pointerdown inside it", async () => {
    seed(
      [
        { id: "g1", entries: [R1], activeKey: R1.key },
        { id: "g2", entries: [R3], activeKey: R3.key },
      ],
      "g2",
    )
    renderGroup()
    expect(useTabStore.getState().projects.A.focusedGroupId).toBe("g2")
    fireEvent.pointerDown(await screen.findByText("report pane"))
    expect(useTabStore.getState().projects.A.focusedGroupId).toBe("g1")
  })

  describe("owner guard", () => {
    it("closes the tab of an artifact that 404s and renders no pane for it", async () => {
      http.route("/api/v1/reports/r1", { detail: "Report not found" }, 404)
      seed([{ id: "g1", entries: [R1, R2], activeKey: R1.key }])
      renderGroup()

      await waitFor(() => expect(keysOf("g1")).toEqual([R2.key]))
      expect(screen.queryByText("report pane")).toBeNull()
    })

    it("relocates the tab of an artifact owned by another project", async () => {
      http.route("/api/v1/reports/r1", () => ({ id: "r1", name: "R", project_id: "B" }))
      seed([{ id: "g1", entries: [R1, R2], activeKey: R1.key }])
      renderGroup()

      await waitFor(() => expect(keysOf("g1")).toEqual([R2.key]))
      expect(useTabStore.getState().redirect).toEqual({
        href: "/projects/B/reports/r1",
        replace: true,
      })
    })

    it("shows the pane while the owner is still unknown", async () => {
      seed([{ id: "g1", entries: [R1], activeKey: R1.key }])
      renderGroup()
      expect(await screen.findByText("report pane")).toBeTruthy()
      expect(keysOf("g1")).toEqual([R1.key])
    })
  })

  describe("failed reads", () => {
    it("renders the message of a 500 in the pane and retry refetches it", async () => {
      pane.reads = true
      http.route("/api/v1/reports/r1", () => ({ id: "r1", name: "R", project_id: "A" }))
      http.route("/api/v1/projects/A/contents", { detail: "Contents unavailable" }, 500)
      seed([{ id: "g1", entries: [R1], activeKey: R1.key }])
      renderGroup()

      expect(await screen.findByText("Contents unavailable")).toBeTruthy()
      expect(screen.queryByText("report pane")).toBeNull()

      http.route("/api/v1/projects/A/contents", { ...EMPTY_CONTENTS })
      fireEvent.click(screen.getByRole("button", { name: "Try again" }))
      expect(await screen.findByText("report pane")).toBeTruthy()
      expect(keysOf("g1")).toEqual([R1.key])
    })
  })
})
