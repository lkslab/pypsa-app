/**
 * The close doors are what stand between a stray middle-click and edits that exist
 * nowhere but memory. Their whole contract is the branch: close straight through
 * when nothing would be lost, raise a confirm when something would.
 */
import { beforeEach, describe, expect, it } from "vitest"
import { closeOthers, closeTab, markDirty, isDirtyKey, removeProject } from "./close"
import { useDialogStore } from "@/stores/dialogs"
import { openTab } from "./actions"
import { tabKey } from "./codec"
import { groupsOf, useTabStore } from "./store"

const REPORT = tabKey({ kind: "report", reportId: "r1", projectId: "p1" })
/** The tab a closeOthers keeps, standing in for "some other clean tab". */
const KEPT = tabKey({ kind: "network", path: "n1", projectId: "p1" })

const openKeys = () => groupsOf(useTabStore.getState()).flatMap((g) => g.entries.map((e) => e.key))
const groupId = () => groupsOf(useTabStore.getState())[0]!.id

beforeEach(() => {
  useTabStore.persist?.clearStorage?.()
  useTabStore.setState(useTabStore.getInitialState())
  useTabStore.getState().setActiveProject("p1")
  useDialogStore.setState({ open: null })
})

describe("closeTab", () => {
  it("closes a clean tab without a word", () => {
    openTab({ kind: "report", reportId: "r1", projectId: "p1" })
    closeTab(groupId(), REPORT)

    expect(openKeys()).not.toContain(REPORT)
    expect(useDialogStore.getState().open).toBeNull()
  })

  it("leaves a dirty tab open and asks instead", () => {
    openTab({ kind: "report", reportId: "r1", projectId: "p1" })
    markDirty(REPORT)
    closeTab(groupId(), REPORT)

    // Still open: the confirm decides, not the guard.
    expect(openKeys()).toContain(REPORT)
    expect(useDialogStore.getState().open).toMatchObject({
      kind: "discard-tab",
      mode: "close",
      tabs: [{ key: REPORT, desc: { kind: "report", reportId: "r1" } }],
    })
  })

  it("the request's discard closes the tab and drops its dirty key", () => {
    openTab({ kind: "report", reportId: "r1", projectId: "p1" })
    markDirty(REPORT)
    closeTab(groupId(), REPORT)
    const request = useDialogStore.getState().open
    if (request?.kind !== "discard-tab") throw new Error("expected discard-tab")
    request.discard()

    expect(openKeys()).not.toContain(REPORT)
    expect(isDirtyKey(REPORT)).toBe(false)
  })
})

describe("closeOthers", () => {
  it("closes the others when none of them hold anything", () => {
    openTab({ kind: "report", reportId: "r1", projectId: "p1" })
    openTab({ kind: "network", path: "n1", projectId: "p1" })
    closeOthers(groupId(), KEPT)

    expect(openKeys()).toEqual([KEPT])
    expect(useDialogStore.getState().open).toBeNull()
  })

  it("asks when one of the tabs it would close is dirty", () => {
    openTab({ kind: "report", reportId: "r1", projectId: "p1" })
    openTab({ kind: "network", path: "n1", projectId: "p1" })
    markDirty(REPORT)
    closeOthers(groupId(), KEPT)

    expect(openKeys()).toContain(REPORT)
    expect(useDialogStore.getState().open).toMatchObject({
      kind: "discard-tab",
      mode: "closeOthers",
      tabs: [{ key: REPORT }],
    })
  })

  it("ignores dirtiness in the tab being kept", () => {
    openTab({ kind: "report", reportId: "r1", projectId: "p1" })
    openTab({ kind: "network", path: "n1", projectId: "p1" })
    // The kept tab keeps its edits, so there is nothing to warn about.
    markDirty(KEPT)
    closeOthers(groupId(), KEPT)

    expect(useDialogStore.getState().open).toBeNull()
    expect(openKeys()).toEqual([KEPT])
  })
})

describe("removeProject", () => {
  it("never asks, even for a dirty tab", () => {
    openTab({ kind: "report", reportId: "r1", projectId: "p1" })
    markDirty(REPORT)
    removeProject("p1")

    expect(useDialogStore.getState().open).toBeNull()
    expect(isDirtyKey(REPORT)).toBe(false)
  })
})
