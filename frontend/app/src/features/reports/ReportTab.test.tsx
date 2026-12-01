/**
 * The report tab end to end, markdown in as blocks, an edit debounced out as
 * markdown with the concurrency token, a 409 adopting the server's copy and
 * stashing the local draft, a viewer with no editing surface, a title edit
 * on the same autosave beat, the empty-report ghost line, and delete closing
 * the tab. ProseMirror measures the DOM, which jsdom does not do, so edits
 * are driven through the editor's own transaction API (exposed as
 * `__reportEditor` in test mode) rather than simulated typing, the same
 * jsdom gap the CodeMirror editor this replaces needed stubbed.
 */
import { fireEvent, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import type { Editor } from "@tiptap/core"
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest"
import { useDialogStore } from "@/stores/dialogs"
import { clearStash, peekStash, stashDraft } from "./drafts"
import { QueryBoundary } from "@/components/QueryBoundary"
import { OwnerGuard, TabProvider } from "@/workspace"
import { useTabStore, type TabEntry } from "@/workspace"
import type { ReportResponse } from "@/lib/api/types"
import { apiRequests, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { DeleteReportConfirm } from "./confirms"
import ReportTab from "./ReportTab"

Range.prototype.getClientRects = () =>
  ({ length: 0, item: () => null, [Symbol.iterator]: [][Symbol.iterator] }) as never
Range.prototype.getBoundingClientRect = () => new DOMRect()

let http: FetchStub

const PROJECT_ID = "p1"
const REPORT_ID = "r1"
const TAB_KEY = `report:${REPORT_ID}`

const report = (partial: Partial<ReportResponse> = {}): ReportResponse => ({
  id: REPORT_ID,
  name: "Overview",
  slug: "overview",
  markdown: "## Section\n\nSome text.",
  project_id: PROJECT_ID,
  effective_role: "owner",
  created_at: "2026-08-04T10:00:00",
  updated_at: "2026-08-04T10:00:00",
  ...partial,
})

const project = {
  id: PROJECT_ID,
  name: "Alpha",
  effective_role: "owner" as const,
  instance_visible: false,
  via_admin: false,
  path_missing: false,
  name_is_default: false,
  created_at: "2026-08-01T00:00:00Z",
  updated_at: "2026-08-01T00:00:00Z",
}

/** Reads the live tab entry so a store-driven state patch re-renders the tab. */
function Harness() {
  const entry = useTabStore((s) => s.projects[PROJECT_ID]?.groups[0].entries[0])
  const open = useDialogStore((s) => s.open)
  const close = useDialogStore((s) => s.close)
  if (!entry) return null
  return (
    <TabProvider groupId="g1" entry={entry} isFocused>
      <QueryBoundary
        notFound={null}
        onNotFound={() => useTabStore.getState().close("g1", entry.key)}
      >
        <OwnerGuard groupId="g1" entry={entry}>
          <QueryBoundary>
            <ReportTab />
          </QueryBoundary>
        </OwnerGuard>
      </QueryBoundary>
      {open?.kind === "delete-report" && (
        <DeleteReportConfirm request={open} onOpenChange={(o) => !o && close()} />
      )}
    </TabProvider>
  )
}

const seedTab = () => {
  const entry: TabEntry = {
    key: TAB_KEY,
    desc: { kind: "report", reportId: REPORT_ID, projectId: PROJECT_ID },
    state: { fields: {}, scratch: {} },
  }
  useTabStore.setState({
    activeProjectId: PROJECT_ID,
    projects: {
      [PROJECT_ID]: {
        groups: [{ id: "g1", entries: [entry], activeKey: TAB_KEY }],
        focusedGroupId: "g1",
      },
    },
  })
}

const setup = () => {
  seedTab()
  renderApp(<Harness />, { stub: http })
}

const liveEditor = () => (globalThis as Record<string, unknown>).__reportEditor as Editor

// The kind lazy-loads its sections; a cold chunk makes the first render slower than findBy's timeout.
beforeAll(() => import("./sections"), 30_000)

beforeEach(() => {
  http = stubFetch()
  http.route("/api/v1/projects/p1", project)
  // The `@` picker's lists load beside the report; empty ones keep them out of the way.
  http.route("/api/v1/runs/", { data: [], meta: { total: 0, count: 0, offset: 0, limit: 500 } })
  http.route("/api/v1/projects/p1/networks", { data: [] })
  http.route("/api/v1/reports/", [])
  clearStash(REPORT_ID)
  useDialogStore.setState({ open: null })
  useTabStore.setState({ projects: {}, activeProjectId: null, dirty: {} })
})

describe("ReportTab", () => {
  it("renders the report's markdown as blocks", async () => {
    http.route("/api/v1/reports/r1", report())
    setup()

    expect(await screen.findByRole("heading", { name: "Section", level: 2 })).toBeInTheDocument()
    expect(screen.getByText("Some text.")).toBeInTheDocument()
  })

  it("renders no section bar, the report's one section fills the pane", async () => {
    http.route("/api/v1/reports/r1", report())
    setup()

    await screen.findByText("Some text.")
    expect(screen.queryByRole("tablist")).not.toBeInTheDocument()
  })

  it("types an edit, then saves the serialized markdown with the token", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    http.route("/api/v1/reports/r1", report())
    setup()

    await vi.waitFor(() => expect(liveEditor()).toBeTruthy())
    liveEditor().chain().focus("end").insertContent(" More.").run()

    // Queued only now, right before the debounce fires the PUT, the initial
    // mount's own GETs must not steal a reply meant for the save.
    http.reply(report({ updated_at: "2026-08-04T10:05:00" }))
    await vi.advanceTimersByTimeAsync(900)

    const put = apiRequests(http).find((r) => r.method === "PUT")
    expect(put).toBeTruthy()
    expect(put?.body).toMatchObject({ updated_at: "2026-08-04T10:00:00" })
    expect((put!.body as { markdown: string }).markdown).toContain("More.")
    vi.useRealTimers()
  })

  it("adopts the server copy on a 409 and stashes the local draft", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    http.route("/api/v1/reports/r1", report())
    setup()

    await vi.waitFor(() => expect(liveEditor()).toBeTruthy())
    liveEditor().chain().focus("end").insertContent(" Mine.").run()

    const server = report({
      markdown: "## Section\n\nTheir text.",
      updated_at: "2026-08-04T11:00:00",
    })
    http.reply({ detail: "This report changed since you opened it.", report: server }, 409)
    await vi.advanceTimersByTimeAsync(900)

    await vi.waitFor(() => expect(screen.getByText("Their text.")).toBeInTheDocument())
    expect(screen.queryByText(/Mine\./)).not.toBeInTheDocument()
    expect(peekStash(REPORT_ID)?.report.markdown).toContain("Mine.")
    vi.useRealTimers()
  })

  it("gives a viewer no editing surface", async () => {
    http.route("/api/v1/reports/r1", report({ effective_role: "viewer" }))
    setup()

    await screen.findByText("Some text.")
    expect(liveEditor().isEditable).toBe(false)
    expect(screen.getByRole("textbox", { name: "Report title" })).toHaveAttribute("readonly")
  })

  it("edits the title and sends the name on the same beat", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    http.route("/api/v1/reports/r1", report())
    setup()

    const title = await screen.findByRole("textbox", { name: "Report title" })
    fireEvent.change(title, { target: { value: "Overview!" } })

    http.reply(report({ name: "Overview!", updated_at: "2026-08-04T10:05:00" }))
    await vi.advanceTimersByTimeAsync(900)
    const put = apiRequests(http).find((r) => r.method === "PUT")
    expect(put).toBeTruthy()
    expect(put?.body).toMatchObject({ name: "Overview!" })
    vi.useRealTimers()
  })

  it("moves focus into the editor body when Enter is pressed in the title", async () => {
    http.route("/api/v1/reports/r1", report())
    setup()

    const title = await screen.findByRole("textbox", { name: "Report title" })
    await vi.waitFor(() => expect(liveEditor()).toBeTruthy())
    title.focus()
    fireEvent.keyDown(title, { key: "Enter" })

    await waitFor(() => expect(liveEditor().isFocused).toBe(true))
  })

  it("does not steal focus when Enter commits an IME composition in the title", async () => {
    http.route("/api/v1/reports/r1", report())
    setup()

    const title = await screen.findByRole("textbox", { name: "Report title" })
    await vi.waitFor(() => expect(liveEditor()).toBeTruthy())
    title.focus()
    fireEvent.keyDown(title, { key: "Enter", isComposing: true })

    // `waitFor`'s own polling window (not a single tick) is what makes this
    // a genuine assertion that the focus move never happens, not just that
    // it hasn't happened yet.
    await expect(
      waitFor(() => expect(liveEditor().isFocused).toBe(true), { timeout: 1000 }),
    ).rejects.toThrow()
    expect(document.activeElement).toBe(title)
  })

  it("clears the title input without ever saving a blank name", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    http.route("/api/v1/reports/r1", report())
    setup()

    const title = await screen.findByRole("textbox", { name: "Report title" })
    fireEvent.change(title, { target: { value: "  " } })
    expect(title).toHaveValue("  ")

    await vi.advanceTimersByTimeAsync(900)
    expect(apiRequests(http).some((r) => r.method === "PUT")).toBe(false)

    // Typing a real name afterwards still commits normally.
    fireEvent.change(title, { target: { value: "New name" } })
    http.reply(report({ name: "New name", updated_at: "2026-08-04T10:05:00" }))
    await vi.advanceTimersByTimeAsync(900)

    const put = apiRequests(http).find((r) => r.method === "PUT")
    expect(put?.body).toMatchObject({ name: "New name" })
    vi.useRealTimers()
  })

  it("shows the placeholder title and the ghost line for an empty report", async () => {
    http.route("/api/v1/reports/r1", report({ name: "", markdown: "" }))
    setup()

    const title = await screen.findByRole("textbox", { name: "Report title" })
    expect(title).toHaveAttribute("placeholder", "Untitled report")
    await waitFor(() => expect(document.querySelector(".is-editor-empty")).toBeInTheDocument())
  })

  it("closes the tab once the delete is confirmed", async () => {
    http.route("/api/v1/reports/r1", report())
    setup()

    await screen.findByText("Some text.")
    await userEvent.click(screen.getByRole("button", { name: "More actions" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete report" }))
    expect(await screen.findByRole("alertdialog")).toBeInTheDocument()

    http.reply({ message: "Report deleted" })
    // The refetch the delete triggers meets the 404 the guard closes on.
    http.route("/api/v1/reports/r1", { detail: "Report not found" }, 404)
    await userEvent.click(screen.getByRole("button", { name: "Delete report" }))

    await waitFor(() =>
      expect(useTabStore.getState().projects[PROJECT_ID]?.groups[0].entries).toHaveLength(0),
    )
  })

  it("clears the report's stash when the delete is confirmed", async () => {
    stashDraft(REPORT_ID, { report: report() })
    http.route("/api/v1/reports/r1", report())
    setup()

    await screen.findByText("Some text.")
    await userEvent.click(screen.getByRole("button", { name: "More actions" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete report" }))
    await screen.findByRole("alertdialog")

    http.reply({ message: "Report deleted" })
    http.route("/api/v1/reports/r1", { detail: "Report not found" }, 404)
    await userEvent.click(screen.getByRole("button", { name: "Delete report" }))

    await waitFor(() => expect(peekStash(REPORT_ID)).toBeUndefined())
  })

  it("keeps the delete confirm open with the error when the delete fails", async () => {
    stashDraft(REPORT_ID, { report: report() })
    http.route("/api/v1/reports/r1", report())
    setup()

    await screen.findByText("Some text.")
    await userEvent.click(screen.getByRole("button", { name: "More actions" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete report" }))
    await screen.findByRole("alertdialog")

    http.reply({ detail: "Database unavailable" }, 500)
    await userEvent.click(screen.getByRole("button", { name: "Delete report" }))

    expect(await screen.findByRole("alert")).toHaveTextContent("Database unavailable")
    expect(screen.getByRole("alertdialog")).toBeInTheDocument()
    expect(useTabStore.getState().projects[PROJECT_ID]?.groups[0].entries).toHaveLength(1)
    expect(peekStash(REPORT_ID)).toBeDefined()
  })

  it("shows a stashed draft as a banner over the fetched copy and discards it", async () => {
    stashDraft(REPORT_ID, { report: report({ markdown: "Mine, unsaved." }) })
    http.route("/api/v1/reports/r1", report())
    setup()

    await screen.findByText("Some text.")
    expect(screen.getByText("Edits from an earlier session were not saved.")).toBeInTheDocument()
    expect(screen.queryByText("Mine, unsaved.")).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "Discard" }))
    expect(
      screen.queryByText("Edits from an earlier session were not saved."),
    ).not.toBeInTheDocument()
    expect(peekStash(REPORT_ID)).toBeUndefined()
  })
})
