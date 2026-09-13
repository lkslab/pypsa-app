/**
 * The draft's saving policy: debounced, flushed on unmount, and losing gracefully
 * to whoever saved first. None of that is visible to tsc, and all of it is what
 * stands between an edit and the edit being kept.
 */
import { act, renderHook, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { useDirtyStore } from "@/stores/dirty"
import { clearStash } from "@/stores/report-drafts"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import type { ReportResponse } from "./blocks"
import { useReportDraft } from "./use-report"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))
const { toast } = await import("sonner")

let http: FetchStub

const report = (partial: Partial<ReportResponse> = {}): ReportResponse => ({
  id: "r1",
  name: "Overview",
  owner: { id: "u1", username: "ada" },
  network_ids: ["n1"],
  content: { sections: [] },
  created_at: "2026-08-04T10:00:00",
  updated_at: "2026-08-04T10:00:00",
  project_id: "p1",
  effective_role: "owner",
  ...partial,
})

const titled = (title: string) => (content: ReportResponse["content"]) => ({
  ...content,
  sections: [{ id: "s1", title, blocks: [] }],
})

function setup(source: ReportResponse | null = report()) {
  const client = testQueryClient()
  return renderHook(() => useReportDraft(source), { wrapper: wrapper(client) })
}

const puts = () => http.requests.filter((r) => r.method === "PUT")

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

describe("useReportDraft", () => {
  it("shows the edit immediately and saves once for a burst", async () => {
    const { result } = setup()

    act(() => result.current.update(titled("First")))
    act(() => result.current.update(titled("Second")))

    expect(result.current.report?.content.sections?.[0].title).toBe("Second")
    expect(puts()).toHaveLength(0)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })

    expect(puts()).toHaveLength(1)
    expect(puts()[0]).toMatchObject({
      path: "/api/v1/reports/r1",
      body: { updated_at: "2026-08-04T10:00:00" },
    })
    const body = puts()[0].body as { content: ReportResponse["content"] }
    expect(body.content.sections?.[0].title).toBe("Second")
  })

  it("takes the server's new token, so the next save is not stale", async () => {
    http.route("/api/v1/reports/r1", report({ updated_at: "2026-08-04T10:00:01" }))
    const { result } = setup()

    act(() => result.current.update(titled("First")))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(result.current.report?.updated_at).toBe("2026-08-04T10:00:01"))

    act(() => result.current.update(titled("Second")))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })

    expect(puts()).toHaveLength(2)
    expect(puts()[1].body).toMatchObject({ updated_at: "2026-08-04T10:00:01" })
  })

  it("flushes a pending save when the tab closes", async () => {
    const { result, unmount } = setup()

    act(() => result.current.update(titled("Unmounted")))
    expect(puts()).toHaveLength(0)

    unmount()
    await vi.waitFor(() => expect(puts()).toHaveLength(1))
  })

  it("adopts the newer version when someone else saved first", async () => {
    const theirs = report({ name: "Theirs", updated_at: "2026-08-04T11:00:00" })
    http.reply({ detail: { message: "changed", report: theirs } }, 409)
    const { result } = setup()

    act(() => result.current.update(titled("Mine")))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })

    await waitFor(() => expect(result.current.report?.name).toBe("Theirs"))
    expect(result.current.report?.updated_at).toBe("2026-08-04T11:00:00")
    expect(result.current.unsaved).toBe(false)
    expect(toast.warning).toHaveBeenCalled()
  })

  it("reports a failed save rather than pretending it landed", async () => {
    http.reply({ detail: "Report not found" }, 404)
    const { result } = setup()

    act(() => result.current.update(titled("Mine")))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })

    await waitFor(() => expect(result.current.unsaved).toBe(true))
    // The edit is still on screen — it just is not saved anywhere.
    expect(result.current.report?.content.sections?.[0].title).toBe("Mine")
    // "Not saved" with no reason leaves the user guessing, so the reason is kept.
    expect(result.current.saveError).toBe("Report not found")
    expect(toast.error).toHaveBeenCalled()
    // And the tab now holds work that exists nowhere else, so closing it must ask.
    expect(isDirty()).toBe(true)
  })

  it("retries the failed save on demand", async () => {
    http.reply({ detail: "The server had a problem." }, 500)
    const { result } = setup()

    act(() => result.current.update(titled("Mine")))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(result.current.unsaved).toBe(true))

    // The next PUT gets the default 200 from the stub.
    await act(async () => {
      result.current.retry()
      await vi.advanceTimersByTimeAsync(100)
    })

    await waitFor(() => expect(result.current.unsaved).toBe(false))
    expect(result.current.saveError).toBeNull()
    expect(puts()).toHaveLength(2)
    expect(isDirty()).toBe(false)
  })

  it("restores edits whose save failed when the tab is opened again", async () => {
    // Report tabs unmount on a plain tab switch, so without this the edits would
    // be gone as soon as the user looked at something else.
    http.reply({ detail: "Report not found" }, 404)
    const source = report()
    const first = renderHook(() => useReportDraft(source), { wrapper: wrapper(testQueryClient()) })

    act(() => first.result.current.update(titled("Mine")))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(first.result.current.unsaved).toBe(true))
    first.unmount()

    // The server still describes the report without the edit, as it would.
    const { result } = setup(source)
    expect(result.current.report?.content.sections?.[0].title).toBe("Mine")
    expect(result.current.unsaved).toBe(true)
    expect(result.current.saveError).toBe("Report not found")
  })

  it("never writes a report the server does not have, and says so", async () => {
    const { result } = setup(report({ id: "" }))

    expect(result.current.unsaved).toBe(true)
    act(() => result.current.update(titled("Local only")))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000)
    })

    expect(puts()).toHaveLength(0)
    expect(result.current.report?.content.sections?.[0].title).toBe("Local only")
  })

  it("renames through the same debounced save", async () => {
    const { result } = setup()

    act(() => result.current.rename("Renamed"))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })

    expect(result.current.report?.name).toBe("Renamed")
    expect(puts()[0].body).toMatchObject({ name: "Renamed" })
  })
})
