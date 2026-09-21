/**
 * The draft's saving policy: debounced, flushed on unmount, losing gracefully
 * (with the loser stashed) to whoever saved first, and restoring a stash on
 * the next mount. None of that is visible to tsc, and all of it is what
 * stands between an edit and the edit being kept. ProseMirror measures the
 * DOM, which jsdom does not do, so edits go through the editor's own
 * transaction API rather than simulated typing.
 */
import { act, renderHook, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { useDirtyStore } from "@/stores/dirty"
import { clearStash, peekStash } from "@/stores/report-drafts"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import type { ReportResponse } from "@/lib/api/client"
import { useReportDoc } from "./use-report-doc"

Range.prototype.getClientRects = () =>
  ({ length: 0, item: () => null, [Symbol.iterator]: [][Symbol.iterator] }) as never
Range.prototype.getBoundingClientRect = () => new DOMRect()

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))
const { toast } = await import("sonner")

let http: FetchStub

const report = (partial: Partial<ReportResponse> = {}): ReportResponse => ({
  id: "r1",
  name: "Overview",
  markdown: "Body.",
  created_at: "2026-08-04T10:00:00",
  updated_at: "2026-08-04T10:00:00",
  project_id: "p1",
  effective_role: "owner",
  ...partial,
})

function setup(reportId = "r1") {
  const client = testQueryClient()
  return renderHook(() => useReportDoc(reportId), { wrapper: wrapper(client) })
}

const puts = () => http.requests.filter((r) => r.method === "PUT")

/** Appends text at the end of the document through a real transaction, so
 *  onUpdate (and the debounce it arms) fires the same way a keystroke would. */
const type = (result: { current: ReturnType<typeof useReportDoc> }, text: string) =>
  act(() => {
    result.current.editor!.chain().focus("end").insertContent(text).run()
  })

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  http = stubFetch()
  vi.mocked(toast.warning).mockClear()
  vi.mocked(toast.error).mockClear()
  // Both outlive a single hook by design, so they have to be reset between tests.
  clearStash("r1")
  useDirtyStore.setState({ keys: {} })
})

const isDirty = () => !!useDirtyStore.getState().keys["report:r1"]

describe("useReportDoc", () => {
  it("debounces a burst of edits into one save", async () => {
    http.route("/api/v1/reports/r1", report())
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    type(result, " First.")
    type(result, " Second.")

    expect(puts()).toHaveLength(0)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })

    expect(puts()).toHaveLength(1)
    expect(puts()[0]).toMatchObject({ path: "/api/v1/reports/r1", body: { updated_at: "2026-08-04T10:00:00" } })
    const body = puts()[0].body as { markdown: string }
    expect(body.markdown).toContain("First.")
    expect(body.markdown).toContain("Second.")
  })

  it("takes the server's new token, so the next save is not stale", async () => {
    http.route("/api/v1/reports/r1", report())
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    type(result, " First.")
    // Queued only now — the initial mount's own GET must not steal a reply
    // meant for the save.
    http.reply(report({ updated_at: "2026-08-04T10:00:01" }))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(result.current.report?.updated_at).toBe("2026-08-04T10:00:01"))

    http.reply(report({ updated_at: "2026-08-04T10:00:02" }))
    type(result, " Second.")
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })

    expect(puts()).toHaveLength(2)
    expect(puts()[1].body).toMatchObject({ updated_at: "2026-08-04T10:00:01" })
  })

  it("flushes a pending save when the tab closes", async () => {
    http.route("/api/v1/reports/r1", report())
    const { result, unmount } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    type(result, " Unmounted.")
    expect(puts()).toHaveLength(0)

    unmount()
    await vi.waitFor(() => expect(puts()).toHaveLength(1))
  })

  it("adopts the newer version when someone else saved first, and stashes the local edit", async () => {
    http.route("/api/v1/reports/r1", report())
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    type(result, " Mine.")
    const theirs = report({ markdown: "Theirs.", updated_at: "2026-08-04T11:00:00" })
    http.reply({ detail: { message: "changed", report: theirs } }, 409)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })

    await waitFor(() => expect(result.current.report?.markdown).toBe("Theirs."))
    expect(result.current.editor?.getText()).toContain("Theirs.")
    expect(result.current.editor?.getText()).not.toContain("Mine.")
    expect(result.current.saveState).toBe("saved")
    expect(toast.warning).toHaveBeenCalled()
    expect(peekStash("r1")?.report.markdown).toContain("Mine.")
  })

  it("reports a failed save rather than pretending it landed", async () => {
    http.route("/api/v1/reports/r1", report())
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    type(result, " Mine.")
    http.reply({ detail: "Report not found" }, 404)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })

    await waitFor(() => expect(result.current.saveState).toBe("error"))
    // "Not saved" with no reason leaves the user guessing, so the reason is kept.
    expect(result.current.saveError).toBe("Report not found")
    expect(toast.error).toHaveBeenCalled()
    // And the tab now holds work that exists nowhere else, so closing it must ask.
    expect(isDirty()).toBe(true)
  })

  it("retries the failed save on demand", async () => {
    http.route("/api/v1/reports/r1", report())
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    type(result, " Mine.")
    http.reply({ detail: "The server had a problem." }, 500)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(result.current.saveState).toBe("error"))

    // The next PUT gets the default 200 from the stub.
    await act(async () => {
      result.current.retry()
      await vi.advanceTimersByTimeAsync(100)
    })

    await waitFor(() => expect(result.current.saveState).toBe("saved"))
    expect(result.current.saveError).toBeNull()
    expect(puts()).toHaveLength(2)
    expect(isDirty()).toBe(false)
  })

  it("restores a stashed edit when the report is opened again", async () => {
    // Report tabs unmount on a plain tab switch, so without this the edits
    // would be gone as soon as the user looked at something else.
    http.route("/api/v1/reports/r1", report())
    const first = setup()
    await waitFor(() => expect(first.result.current.editor).toBeTruthy())

    type(first.result, " Mine.")
    http.reply({ detail: "Report not found" }, 404)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(first.result.current.saveState).toBe("error"))
    first.unmount()

    // The server still describes the report without the edit, as it would.
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())
    expect(result.current.editor?.getText()).toContain("Mine.")
    expect(result.current.saveState).toBe("error")
    expect(result.current.saveError).toBe("Report not found")
  })

  it("renames through the same debounced save", async () => {
    http.route("/api/v1/reports/r1", report())
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    act(() => result.current.rename("Renamed"))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })

    expect(result.current.report?.name).toBe("Renamed")
    expect(puts()[0].body).toMatchObject({ name: "Renamed" })
  })
})
