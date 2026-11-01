/**
 * The guard is what stands between a stray middle-click and edits that exist
 * nowhere but memory. Its whole contract is the branch: close straight through
 * when nothing would be lost, raise a confirm when something would.
 */
import { beforeEach, describe, expect, it } from "vitest"
import { requestCloseOthers, requestCloseTab } from "./close-guard"
import { useDialogStore } from "@/stores/dialogs"
import { markDirty, useDirtyStore } from "./dirty"
import { openTab } from "./open"
import { tabKey } from "./codec"
import { groupsOf, useTabStore } from "./store"

const REPORT = tabKey({ kind: "report", reportId: "r1" })
/** The tab a closeOthers keeps, standing in for "some other clean tab". */
const KEPT = tabKey({ kind: "network", path: "n1" })

const openKeys = () => groupsOf(useTabStore.getState()).flatMap((g) => g.entries.map((e) => e.key))
const groupId = () => groupsOf(useTabStore.getState())[0]!.id

beforeEach(() => {
  useTabStore.persist?.clearStorage?.()
  useTabStore.setState(useTabStore.getInitialState())
  useTabStore.getState().setActiveProject("p1")
  useDirtyStore.setState({ keys: {} })
  useDialogStore.setState({ open: null })
})

describe("requestCloseTab", () => {
  it("closes a clean tab without a word", () => {
    openTab({ kind: "report", reportId: "r1" })
    requestCloseTab(groupId(), REPORT)

    expect(openKeys()).not.toContain(REPORT)
    expect(useDialogStore.getState().open).toBeNull()
  })

  it("leaves a dirty tab open and asks instead", () => {
    openTab({ kind: "report", reportId: "r1" })
    markDirty(REPORT)
    requestCloseTab(groupId(), REPORT)

    // Still open: the confirm decides, not the guard.
    expect(openKeys()).toContain(REPORT)
    expect(useDialogStore.getState().open).toMatchObject({
      kind: "discardTab",
      key: REPORT,
      mode: "close",
    })
  })
})

describe("requestCloseOthers", () => {
  it("closes the others when none of them hold anything", () => {
    openTab({ kind: "report", reportId: "r1" })
    openTab({ kind: "network", path: "n1" })
    requestCloseOthers(groupId(), KEPT)

    expect(openKeys()).toEqual([KEPT])
    expect(useDialogStore.getState().open).toBeNull()
  })

  it("asks when one of the tabs it would close is dirty", () => {
    openTab({ kind: "report", reportId: "r1" })
    openTab({ kind: "network", path: "n1" })
    markDirty(REPORT)
    requestCloseOthers(groupId(), KEPT)

    expect(openKeys()).toContain(REPORT)
    expect(useDialogStore.getState().open).toMatchObject({ kind: "discardTab", mode: "closeOthers" })
  })

  it("ignores dirtiness in the tab being kept", () => {
    openTab({ kind: "report", reportId: "r1" })
    openTab({ kind: "network", path: "n1" })
    // The kept tab keeps its edits, so there is nothing to warn about.
    markDirty(KEPT)
    requestCloseOthers(groupId(), KEPT)

    expect(useDialogStore.getState().open).toBeNull()
    expect(openKeys()).toEqual([KEPT])
  })
})
