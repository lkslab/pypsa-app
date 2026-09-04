/**
 * A report is authored rather than uploaded, so deleting one destroys work that
 * cannot be recreated from a file. These tests hold the confirm step in place —
 * before it existed, both call sites deleted straight from a dropdown item.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { markDirty, useDirtyStore } from "@/stores/dirty"
import { peekStash, stashDraft } from "@/stores/report-drafts"
import { groupsOf, openTab, tabKey, useTabStore } from "@/stores/tabs"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { DeleteReportConfirm, DiscardEditsConfirm } from "./confirms"
import type { ReportResponse } from "./blocks"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  useTabStore.persist?.clearStorage?.()
  useTabStore.setState(useTabStore.getInitialState())
  useTabStore.getState().setActiveProject("p1")
  useDirtyStore.setState({ keys: {} })
})

const setup = () => {
  const onOpenChange = vi.fn()
  const Wrapper = wrapper(testQueryClient())
  render(
    <Wrapper>
      <DeleteReportConfirm
        request={{ kind: "deleteReport", id: "r1", label: "Belgium 2040" }}
        onOpenChange={onOpenChange}
      />
    </Wrapper>,
  )
  return { onOpenChange }
}

const deleted = () => http.requests.find((r) => r.method === "DELETE")

describe("DeleteReportConfirm", () => {
  it("names the report it is about to delete", () => {
    setup()
    expect(screen.getByText("Delete report?")).toBeInTheDocument()
    expect(screen.getByText(/Belgium 2040/)).toBeInTheDocument()
  })

  it("says the attached networks survive", () => {
    setup()
    expect(screen.getByText(/networks it reads stay/i)).toBeInTheDocument()
  })

  it("deletes only once confirmed", async () => {
    const { onOpenChange } = setup()
    await userEvent.click(screen.getByRole("button", { name: "Delete report" }))
    await waitFor(() => expect(deleted()).toBeDefined())
    expect(deleted()?.path).toBe("/api/v1/reports/r1")
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
  })

  it("sends nothing on cancel", async () => {
    const { onOpenChange } = setup()
    await userEvent.click(screen.getByRole("button", { name: "Keep report" }))
    expect(deleted()).toBeUndefined()
    expect(onOpenChange.mock.calls[0]?.[0]).toBe(false)
  })

  it("closes the deleted report's tab", async () => {
    useTabStore.getState().open({ kind: "report", reportId: "r1" })
    setup()
    await userEvent.click(screen.getByRole("button", { name: "Delete report" }))

    await waitFor(() => {
      const open = groupsOf(useTabStore.getState()).flatMap((g) => g.entries.map((e) => e.key))
      expect(open.some((k) => k.includes("r1"))).toBe(false)
    })
  })
})

describe("DiscardEditsConfirm", () => {
  const KEY = tabKey({ kind: "report", reportId: "r1" })
  const openKeys = () => groupsOf(useTabStore.getState()).flatMap((g) => g.entries.map((e) => e.key))

  /** A dirty report tab, as the guard would have found it. */
  const dirtyTab = () => {
    openTab({ kind: "report", reportId: "r1" })
    markDirty(KEY)
    stashDraft("r1", {
      report: { id: "r1", name: "Belgium 2040" } as ReportResponse,
      error: "Report not found",
    })
    return groupsOf(useTabStore.getState())[0]!.id
  }

  const discard = (groupId: string) => {
    const onOpenChange = vi.fn()
    const Wrapper = wrapper(testQueryClient())
    render(
      <Wrapper>
        <DiscardEditsConfirm
          request={{ kind: "discardTab", groupId, key: KEY, mode: "close" }}
          onOpenChange={onOpenChange}
        />
      </Wrapper>,
    )
    return { onOpenChange }
  }

  it("closes the tab and lets the held edits go once confirmed", async () => {
    const groupId = dirtyTab()
    const { onOpenChange } = discard(groupId)
    await userEvent.click(screen.getByRole("button", { name: "Discard changes" }))

    expect(openKeys()).not.toContain(KEY)
    // Nothing left behind: a stale stash would resurface on the next open.
    expect(peekStash("r1")).toBeUndefined()
    expect(useDirtyStore.getState().keys[KEY]).toBeUndefined()
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
  })

  it("leaves the tab and the edits alone on cancel", async () => {
    const groupId = dirtyTab()
    const { onOpenChange } = discard(groupId)
    await userEvent.click(screen.getByRole("button", { name: "Keep editing" }))

    expect(openKeys()).toContain(KEY)
    expect(peekStash("r1")).toBeDefined()
    expect(useDirtyStore.getState().keys[KEY]).toBe(true)
    expect(onOpenChange.mock.calls[0]?.[0]).toBe(false)
  })

  it("says the edits could not be saved, rather than just asking to confirm", () => {
    discard(dirtyTab())
    expect(screen.getByText(/could not be saved/i)).toBeInTheDocument()
  })
})
