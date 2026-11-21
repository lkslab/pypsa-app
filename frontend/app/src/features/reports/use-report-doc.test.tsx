/**
 * The draft's saving policy, debounced, flushed on unmount, losing gracefully
 * (with the loser stashed) to whoever saved first, and restoring a stash on
 * the next mount. None of that is visible to tsc, and all of it is what
 * stands between an edit and the edit being kept. ProseMirror measures the
 * DOM, which jsdom does not do, so edits go through the editor's own
 * transaction API rather than simulated typing.
 */
import { act, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { clearDirty, isDirtyKey, useTabStore } from "@/workspace"
import { clearStash, peekStash, stashDraft } from "./drafts"
import {
  renderAppHook,
  stubFetch,
  testQueryClient,
  toasts,
  type FetchStub,
} from "@/test/query-harness"
import type { ReportResponse } from "@/lib/api/types"
import { useReportDoc } from "./use-report-doc"

Range.prototype.getClientRects = () =>
  ({ length: 0, item: () => null, [Symbol.iterator]: [][Symbol.iterator] }) as never
Range.prototype.getBoundingClientRect = () => new DOMRect()

let http: FetchStub

const report = (partial: Partial<ReportResponse> = {}): ReportResponse => ({
  id: "r1",
  name: "Overview",
  slug: "overview",
  markdown: "Body.",
  created_at: "2026-08-04T10:00:00",
  updated_at: "2026-08-04T10:00:00",
  project_id: "p1",
  effective_role: "owner",
  ...partial,
})

function setup(reportId = "r1") {
  const client = testQueryClient()
  return renderAppHook(() => useReportDoc(reportId), { stub: http, client })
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
  // The `@` picker's lists load beside the report; empty ones keep them out of the way.
  http.route("/api/v1/runs/", { data: [], meta: { total: 0, count: 0, offset: 0, limit: 500 } })
  http.route("/api/v1/projects/p1/networks", { data: [] })
  http.route("/api/v1/reports/", [])
  // Both outlive a single hook by design, so they have to be reset between tests.
  clearStash("r1")
  clearDirty("report:r1")
  // Dirty state only exists for an open tab.
  useTabStore.setState(useTabStore.getInitialState())
  useTabStore.getState().setActiveProject("p1")
  useTabStore.getState().open({ kind: "report", reportId: "r1", projectId: "p1" })
})

/** GET body for the hand-rolled fetch mocks: the report, or an empty list for the `@` picker's reads. */
function getBody(url: string): unknown {
  const path = new URL(url).pathname
  if (path === "/api/v1/runs/")
    return { data: [], meta: { total: 0, count: 0, offset: 0, limit: 500 } }
  if (path.endsWith("/networks")) return { data: [] }
  if (path === "/api/v1/reports/") return []
  return report()
}

const isDirty = () => isDirtyKey("report:r1")

describe("useReportDoc", () => {
  it("stays idle with no edits — an open tab issues no save", async () => {
    http.route("/api/v1/reports/r1", report())
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    // Several debounce beats, not just one, a save that re-arms itself
    // (e.g. from `setEditable` emitting its own update) would show up here.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })

    expect(puts()).toHaveLength(0)
  })

  it("a viewer issues no save and never marks the tab dirty", async () => {
    http.route("/api/v1/reports/r1", report({ effective_role: "viewer" }))
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    // Queued only now, the initial mount's own GET must not steal a reply
    // meant for a save. Consumed only if something spuriously saves anyway,
    // a real server would refuse a viewer's write.
    http.reply({ detail: "Forbidden" }, 403)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })

    expect(puts()).toHaveLength(0)
    expect(isDirty()).toBe(false)
  })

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
    expect(puts()[0]).toMatchObject({
      path: "/api/v1/reports/r1",
      body: { updated_at: "2026-08-04T10:00:00" },
    })
    const body = puts()[0].body as { markdown: string }
    expect(body.markdown).toContain("First.")
    expect(body.markdown).toContain("Second.")
  })

  it("takes the server's new token, so the next save is not stale", async () => {
    http.route("/api/v1/reports/r1", report())
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    type(result, " First.")
    // Queued only now, the initial mount's own GET must not steal a reply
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

  it("keeps a queued save's token in step with the one that lands first", async () => {
    // A custom fetch mock, not the shared stub, this needs a first PUT whose
    // response resolves on command, so a second edit can be made, and its
    // own save queued, while the first is still in flight.
    const putBodies: unknown[] = []
    let resolveFirstPut!: (response: Response) => void
    const firstPutGate = new Promise<Response>((resolve) => {
      resolveFirstPut = resolve
    })
    const json = (body: unknown) =>
      new Response(JSON.stringify(body), {
        status: 200,
        headers: { "content-type": "application/json" },
      })
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: Request | string, init?: RequestInit) => {
        const request = typeof input === "string" ? new Request(input, init) : input
        if (request.method !== "PUT") return json(getBody(request.url))
        const text = await request.clone().text()
        const body = text ? JSON.parse(text) : null
        putBodies.push(body)
        if (putBodies.length === 1) return firstPutGate
        return json(report({ updated_at: (body as { updated_at: string }).updated_at }))
      }),
    )

    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    type(result, " First.")
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(putBodies).toHaveLength(1))

    // A second edit while the first save is still in flight, its own save
    // is queued behind the first, not sent yet.
    type(result, " Second.")
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    expect(putBodies).toHaveLength(1)

    // The first save lands with a fresh token.
    await act(async () => {
      resolveFirstPut(json(report({ updated_at: "2026-08-04T10:00:01" })))
    })

    // The queued save must read that fresh token at send time, not the one
    // it captured before the first save landed, otherwise it 409s against
    // the app's own just-completed save and wipes the second edit.
    await waitFor(() => expect(putBodies).toHaveLength(2))
    expect(putBodies[1]).toMatchObject({ updated_at: "2026-08-04T10:00:01" })
  })

  it("aborts a save queued behind a conflict instead of silently overwriting the adopted version", async () => {
    // Same custom fetch mock as above, a first PUT that resolves on command,
    // so a second edit's save is genuinely queued (not yet sent) when the
    // first one's answer arrives.
    const putBodies: unknown[] = []
    let resolveFirstPut!: (response: Response) => void
    const firstPutGate = new Promise<Response>((resolve) => {
      resolveFirstPut = resolve
    })
    const json = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), {
        status,
        headers: { "content-type": "application/json" },
      })
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: Request | string, init?: RequestInit) => {
        const request = typeof input === "string" ? new Request(input, init) : input
        if (request.method !== "PUT") return json(getBody(request.url))
        const text = await request.clone().text()
        const body = text ? JSON.parse(text) : null
        putBodies.push(body)
        if (putBodies.length === 1) return firstPutGate
        // Reaching the network at all is the bug, this PUT would carry the
        // stale pre-conflict markdown, silently overwriting what the app
        // just adopted from the co-author who saved first.
        return json(report({ updated_at: "should-never-land" }))
      }),
    )

    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    type(result, " First.")
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(putBodies).toHaveLength(1))

    // A second edit while the first save is still in flight, its own save
    // is queued behind the first, not sent yet.
    type(result, " Second.")
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    expect(putBodies).toHaveLength(1)

    // The first save 409s, a co-author saved first.
    const theirs = report({ markdown: "Theirs.", updated_at: "2026-08-04T11:00:00" })
    await act(async () => {
      resolveFirstPut(
        json({ detail: "This report changed since you opened it.", report: theirs }, 409),
      )
    })
    await waitFor(() => expect(result.current.report?.markdown).toBe("Theirs."))

    // The queued second save must never reach the network at all.
    expect(putBodies).toHaveLength(1)
    expect(result.current.editor?.getText()).toContain("Theirs.")
    expect(result.current.editor?.getText()).not.toContain("Second.")
    // The stash the conflict wrote must survive, a successful queued save
    // would otherwise clear it along with the edit it protects.
    expect(peekStash("r1")).toBeTruthy()
    // Dropping a queued edit is not a clean save, the beat must say so.
    expect(result.current.saveState).not.toBe("saved")
  })

  it("stashes edits typed while the in-flight save's PUT is still pending, not just the pre-flush snapshot, and never re-arms after adoption", async () => {
    // A custom fetch mock, not the shared stub, this needs the first PUT's
    // response to resolve on command, so a second edit can land in the live
    // editor while that PUT is still outstanding. A second PUT, if one were
    // ever sent, gets a distinct, recognizable response — reaching the
    // network at all is the bug.
    const putBodies: unknown[] = []
    let resolveFirstPut!: (response: Response) => void
    const firstPutGate = new Promise<Response>((resolve) => {
      resolveFirstPut = resolve
    })
    const json = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), {
        status,
        headers: { "content-type": "application/json" },
      })
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: Request | string, init?: RequestInit) => {
        const request = typeof input === "string" ? new Request(input, init) : input
        if (request.method !== "PUT") return json(getBody(request.url))
        const text = await request.clone().text()
        putBodies.push(text ? JSON.parse(text) : null)
        if (putBodies.length === 1) return firstPutGate
        return json(report({ updated_at: "should-never-land" }))
      }),
    )

    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    type(result, " First.")
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(putBodies).toHaveLength(1))

    // Typed while the PUT above is still in flight — not yet sent anywhere,
    // since the debounce for this edit hasn't fired, but it does re-arm the
    // debounce timer.
    type(result, " Second.")

    // The in-flight save 409s, a co-author saved first.
    const theirs = report({ markdown: "Theirs.", updated_at: "2026-08-04T11:00:00" })
    await act(async () => {
      resolveFirstPut(
        json({ detail: "This report changed since you opened it.", report: theirs }, 409),
      )
    })
    await waitFor(() => expect(result.current.report?.markdown).toBe("Theirs."))

    // The stash must hold both edits — the debounce snapshot captured before
    // the PUT was sent, plus whatever was typed while it was still pending.
    const stash = peekStash("r1")
    expect(stash?.report.markdown).toContain("First.")
    expect(stash?.report.markdown).toContain("Second.")

    // The debounce armed by "Second." must not survive the adoption: past
    // its 800ms, no further PUT lands and the stash the conflict just wrote
    // is still intact, not wiped by a spurious save's own success path.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    expect(putBodies).toHaveLength(1)
    expect(peekStash("r1")?.report.markdown).toContain("Second.")
  })

  it("ignores an interleaved refetch while a save is pending, then still 409s to the existing conflict path", async () => {
    http.route("/api/v1/reports/r1", report())
    const { result, client } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    // A save is queued (debounced, not yet sent) when a refetch — the
    // assistant saving elsewhere — lands with genuinely newer content.
    type(result, " Mine.")
    http.route(
      "/api/v1/reports/r1",
      report({ markdown: "From elsewhere.", updated_at: "2026-08-04T10:30:00" }),
    )
    await act(async () => {
      await client.refetchQueries({ queryKey: ["report", "r1"] })
    })

    // The pending save takes priority: the refetch is ignored entirely.
    expect(result.current.editor?.getText()).toContain("Mine.")
    expect(result.current.editor?.getText()).not.toContain("From elsewhere.")
    expect(result.current.report?.updated_at).toBe("2026-08-04T10:00:00")

    // The pending save then flushes, based on the pre-refetch token, and 409s —
    // a co-author (not the assistant) actually saved first.
    const theirs = report({ markdown: "Theirs.", updated_at: "2026-08-04T11:00:00" })
    http.reply({ detail: "This report changed since you opened it.", report: theirs }, 409)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })

    await waitFor(() => expect(result.current.report?.markdown).toBe("Theirs."))
    expect(result.current.editor?.getText()).toContain("Theirs.")
    expect(result.current.editor?.getText()).not.toContain("Mine.")
    expect(result.current.editor?.getText()).not.toContain("From elsewhere.")
    expect(peekStash("r1")?.report.markdown).toContain("Mine.")
    expect(peekStash("r1")?.report.markdown).not.toContain("From elsewhere.")
  })

  it("treats a report's own save response as a no-op — it does not re-set the editor a second time", async () => {
    http.route("/api/v1/reports/r1", report())
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    const setContent = vi.spyOn(result.current.editor!.commands, "setContent")
    type(result, " Mine.")
    http.reply(report({ markdown: " Mine.\nBody.", updated_at: "2026-08-04T10:05:00" }))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(result.current.saveState).toBe("saved"))
    await waitFor(() => expect(result.current.report?.updated_at).toBe("2026-08-04T10:05:00"))

    // The success path's own `useSaveReport.onSuccess` (`setQueryData`) hands
    // `useReport` a refetch carrying the exact token `apply` just set. The
    // idle-adoption effect must read that as a no-op, not call `setContent` a
    // second time.
    expect(setContent).not.toHaveBeenCalled()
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
    http.reply({ detail: "This report changed since you opened it.", report: theirs }, 409)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })

    await waitFor(() => expect(result.current.report?.markdown).toBe("Theirs."))
    expect(result.current.editor?.getText()).toContain("Theirs.")
    expect(result.current.editor?.getText()).not.toContain("Mine.")
    expect(result.current.saveState).toBe("saved")
    expect(toasts()).toEqual([
      expect.objectContaining({ kind: "warning", action: "Copy my version" }),
    ])
    expect(peekStash("r1")?.report.markdown).toContain("Mine.")
  })

  it("stashes the losing edit with the server's own token, so a restored draft can actually save", async () => {
    http.route("/api/v1/reports/r1", report())
    const first = setup()
    await waitFor(() => expect(first.result.current.editor).toBeTruthy())

    type(first.result, " Mine.")
    const theirs = report({ markdown: "Theirs.", updated_at: "2026-08-04T11:00:00" })
    http.reply({ detail: "This report changed since you opened it.", report: theirs }, 409)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(first.result.current.report?.markdown).toBe("Theirs."))

    // The stash must carry the server's now-current token, not the one the
    // rejected write was based on, otherwise a save from the restored draft
    // 409s again immediately and the edit can never land.
    expect(peekStash("r1")?.report.updated_at).toBe("2026-08-04T11:00:00")

    first.unmount()

    // Reopen, the server now describes the adopted version, and the stash
    // (still holding `Mine.`) is offered as a draft to restore.
    http.route("/api/v1/reports/r1", theirs)
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())
    expect(result.current.editor?.getText()).toContain("Theirs.")
    act(() => result.current.draft?.restore())
    expect(result.current.editor?.getText()).toContain("Mine.")

    http.reply(report({ markdown: "Mine. More.", updated_at: "2026-08-04T12:00:00" }))
    act(() => result.current.editor!.chain().focus("end").insertContent(" More.").run())
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })

    await waitFor(() => expect(result.current.saveState).toBe("saved"))
    expect(result.current.report?.updated_at).toBe("2026-08-04T12:00:00")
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
    // `Not saved` with no reason leaves the user guessing, so the reason is kept.
    expect(result.current.saveError).toBe("Report not found")
    expect(toasts().map((t) => t.kind)).toContain("error")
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

  it("offers a stashed edit as a draft when the report is opened again", async () => {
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
    expect(result.current.editor?.getText()).not.toContain("Mine.")
    expect(result.current.draft?.markdown).toContain("Mine.")
  })

  it("arms the beforeunload guard while a save is merely pending, not only once one has failed", async () => {
    http.route("/api/v1/reports/r1", report())
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    // Still inside the 800ms debounce window, nothing has failed, nothing
    // has even been sent yet.
    type(result, " Mid-debounce.")
    const event = new Event("beforeunload", { cancelable: true })
    window.dispatchEvent(event)

    expect(event.defaultPrevented).toBe(true)
  })

  it("adopts a refetch's newer content while idle and arms no save", async () => {
    http.route("/api/v1/reports/r1", report())
    const { result, client } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    http.route(
      "/api/v1/reports/r1",
      report({ markdown: "From the assistant.", updated_at: "2026-08-04T12:00:00" }),
    )
    await act(async () => {
      await client.refetchQueries({ queryKey: ["report", "r1"] })
    })

    await waitFor(() => expect(result.current.editor?.getText()).toContain("From the assistant."))
    expect(result.current.report?.updated_at).toBe("2026-08-04T12:00:00")
    expect(result.current.saveState).toBe("saved")

    // No further debounce beat should fire a save — adoption must arm none.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    expect(puts()).toHaveLength(0)
  })

  it("seeds the fetched copy on remount and offers the stash as a draft", async () => {
    stashDraft("r1", {
      report: report({ markdown: "Mine, unsaved.", updated_at: "2026-08-04T10:30:00" }),
    })
    http.route(
      "/api/v1/reports/r1",
      report({ markdown: "From elsewhere, twice.", updated_at: "2026-08-04T12:00:00" }),
    )

    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    expect(result.current.editor?.getText()).toContain("From elsewhere, twice.")
    expect(result.current.editor?.getText()).not.toContain("Mine, unsaved.")
    expect(result.current.draft?.markdown).toBe("Mine, unsaved.")
    expect(puts()).toHaveLength(0)
  })

  it("restores the draft into the editor and saves it under the fetched token", async () => {
    stashDraft("r1", { report: report({ markdown: "Mine, unsaved." }) })
    http.route(
      "/api/v1/reports/r1",
      report({ markdown: "From elsewhere.", updated_at: "2026-08-04T12:00:00" }),
    )
    const { result } = setup()
    await waitFor(() => expect(result.current.draft).toBeTruthy())

    http.reply(report({ markdown: "Mine, unsaved.", updated_at: "2026-08-04T12:05:00" }))
    await act(async () => {
      result.current.draft?.restore()
      await vi.advanceTimersByTimeAsync(900)
    })

    expect(result.current.editor?.getText()).toContain("Mine, unsaved.")
    expect(result.current.draft).toBeNull()
    expect(peekStash("r1")).toBeUndefined()
    expect(puts()).toHaveLength(1)
    expect(JSON.stringify(puts()[0])).toContain("2026-08-04T12:00:00")
  })

  it("restores the banner's draft even after the stash was overwritten", async () => {
    stashDraft("r1", { report: report({ markdown: "Mine, unsaved." }) })
    http.route(
      "/api/v1/reports/r1",
      report({ markdown: "From elsewhere.", updated_at: "2026-08-04T12:00:00" }),
    )
    const { result } = setup()
    await waitFor(() => expect(result.current.draft).toBeTruthy())

    // A later failed save overwrites the stash while the banner is showing.
    stashDraft("r1", { report: report({ markdown: "Overwritten." }) })
    http.reply(report({ markdown: "Mine, unsaved.", updated_at: "2026-08-04T12:05:00" }))
    await act(async () => {
      result.current.draft?.restore()
      await vi.advanceTimersByTimeAsync(900)
    })

    expect(result.current.editor?.getText()).toContain("Mine, unsaved.")
    expect(result.current.editor?.getText()).not.toContain("Overwritten.")
  })

  it("discards the draft and clears the stash", async () => {
    stashDraft("r1", { report: report({ markdown: "Mine, unsaved." }) })
    http.route("/api/v1/reports/r1", report())
    const { result } = setup()
    await waitFor(() => expect(result.current.draft).toBeTruthy())

    act(() => result.current.draft?.discard())

    expect(result.current.draft).toBeNull()
    expect(peekStash("r1")).toBeUndefined()
  })

  it("adopts a later refetch that arrives after a resolved conflict", async () => {
    // A conflict resolves (stash written, saveError cleared, editor holding
    // the server's copy) and the tab stays mounted. The stash survives the
    // resolution — it is only cleared by a later successful save, an
    // explicit discard, or deletion — so a subsequent assistant push must
    // still be adopted, not blocked by the mere presence of that stash.
    http.route("/api/v1/reports/r1", report())
    const { result, client } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    type(result, " Mine.")
    const theirs = report({ markdown: "Theirs.", updated_at: "2026-08-04T11:00:00" })
    http.reply({ detail: "This report changed since you opened it.", report: theirs }, 409)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(result.current.report?.markdown).toBe("Theirs."))
    expect(result.current.saveState).toBe("saved")
    expect(peekStash("r1")).toBeTruthy()

    // A later assistant push lands with a newer token while the stash from
    // the resolved conflict is still sitting there.
    http.route(
      "/api/v1/reports/r1",
      report({ markdown: "From the assistant, later.", updated_at: "2026-08-04T13:00:00" }),
    )
    await act(async () => {
      await client.refetchQueries({ queryKey: ["report", "r1"] })
    })

    await waitFor(() =>
      expect(result.current.editor?.getText()).toContain("From the assistant, later."),
    )
    expect(result.current.editor?.getText()).not.toContain("Theirs.")
    expect(result.current.report?.updated_at).toBe("2026-08-04T13:00:00")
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
