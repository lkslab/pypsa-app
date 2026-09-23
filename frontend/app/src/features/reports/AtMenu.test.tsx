/**
 * The `@`-triggered reference picker, exercised on a real (mounted) editor the
 * same way `SlashMenu.test.tsx` drives the block menu: typing `@` opens it
 * because `insertContent` runs a genuine transaction the suggestion plugin's
 * own state watches. ArrowDown/Enter/Escape go through real `keydown` events
 * dispatched on the ProseMirror DOM node instead, since `@tiptap/suggestion`'s
 * `handleKeyDown` is a view prop, not something reachable through the editor's
 * command API - `deleteSelection`/`selectNodeBackward` and the like resolve
 * entirely at the ProseMirror-model level, so they work fine under jsdom, but
 * a literal single-character Backspace relies on native contentEditable text
 * mutation, which jsdom does not implement; the Backspace test below instead
 * deletes the atom's own span directly, the same seam
 * `EntityRefNodeView.test.tsx`'s "deletes as one unit" case uses.
 */
import { render, screen, waitFor, fireEvent } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import type { Editor } from "@tiptap/core"
import { EditorContent } from "@tiptap/react"
import { useEffect, useState } from "react"
import { afterEach, beforeEach, describe, expect, it } from "vitest"
import { stubFetch, testQueryClient, wrapper, type FetchStub, type RecordedRequest } from "@/test/query-harness"
import { useTabStore } from "@/stores/tabs"
import type { NetworkResponse, ReportListItem, RunResponse } from "@/lib/api/client"
import { AT_PAGE } from "./at-items"
import { editorMarkdown, newReportEditor } from "./doc/editor"
import { ENTITY_REF_NAME } from "./doc/entity-ref-node"

Range.prototype.getClientRects = () =>
  ({ length: 0, item: () => null, [Symbol.iterator]: [][Symbol.iterator] }) as never
Range.prototype.getBoundingClientRect = () => new DOMRect()

let editor: Editor

const PROJECT_ID = "p1"

function Harness() {
  const [instance] = useState(() =>
    newReportEditor({ content: "", editable: true, atPicker: { projectId: PROJECT_ID } }),
  )
  useEffect(() => {
    editor = instance
    return () => instance.destroy()
  }, [instance])
  return <EditorContent editor={instance} />
}

const setup = () => render(<Harness />, { wrapper: wrapper(testQueryClient()) })

const openMenu = () => {
  editor.commands.insertContent("@")
  return screen.findByRole("listbox", { name: "Insert reference" })
}

function pmDom(): HTMLElement {
  const el = document.querySelector(".ProseMirror")
  if (!el) throw new Error("editor not mounted")
  return el as HTMLElement
}

function entityRefSpan(target: Editor): { from: number; to: number } {
  let found: { from: number; to: number } | null = null
  target.state.doc.descendants((node, pos) => {
    if (node.type.name === ENTITY_REF_NAME) found = { from: pos, to: pos + node.nodeSize }
  })
  if (!found) throw new Error("no entityRef node in the doc")
  return found
}

/** Pulls the `filter_q`'s `text` node value, the way `fetchRunItems`/`fetchNetworkItems`
 *  encode the picker's query - undefined for a bare `@` with no query typed yet. */
function textQuery(url: string): string | undefined {
  const raw = new URL(url).searchParams.get("filter_q")
  if (!raw) return undefined
  const parsed = JSON.parse(raw) as { type: string; value?: string; children?: { type: string; value?: string }[] }
  const node = parsed.type === "text" ? parsed : parsed.children?.find((c) => c.type === "text")
  return node?.value
}

const RUN_CO2: RunResponse = {
  id: "11111111-1111-4111-8111-111111111111",
  project_id: PROJECT_ID,
  effective_role: "editor",
  backend: { id: "b1", name: "local", is_active: true },
  configfile: "config/co2-target.yaml",
  workflow: "https://github.com/PyPSA/pypsa-eur",
  status: "RUNNING",
  kind: "study",
  created_at: "2026-01-01T00:00:00Z",
  has_config_snapshot: false,
  monitored: false,
  networks: [],
}

const RUN_OTHER: RunResponse = {
  ...RUN_CO2,
  id: "22222222-2222-4222-8222-222222222222",
  configfile: "config/baseline.yaml",
  status: "COMPLETED",
}

const NETWORK: NetworkResponse = {
  id: "n1",
  project_id: PROJECT_ID,
  effective_role: "editor",
  filename: "base.nc",
  name: "Base scenario",
  created_at: "2026-01-01T00:00:00Z",
  record_missing: false,
  source_run_id: RUN_CO2.id,
}

const REPORT: ReportListItem = {
  id: "rep1",
  project_id: PROJECT_ID,
  effective_role: "editor",
  name: "Weekly summary",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
}

/** Routes the three list endpoints `fetchAtItems` calls. `runs`/`networks` emulate the
 *  server's own text filtering (against `configfile`/`name`) since the picker relies on
 *  that server-side narrowing; reports filter client-side in `at-items.ts` itself, so that
 *  route is a plain standing list. */
function routeAtItems(http: FetchStub, runs: RunResponse[], networks: NetworkResponse[], reports: ReportListItem[]) {
  http.route("/api/v1/runs/", (request: RecordedRequest) => {
    const query = textQuery(request.url)?.toLowerCase()
    const rows = query ? runs.filter((r) => (r.configfile ?? "").toLowerCase().includes(query)) : runs
    return { data: rows, meta: { total: rows.length, count: rows.length, offset: 0, limit: AT_PAGE } }
  })
  http.route("/api/v1/networks/", (request: RecordedRequest) => {
    const query = textQuery(request.url)?.toLowerCase()
    const rows = query ? networks.filter((n) => (n.name || n.filename).toLowerCase().includes(query)) : networks
    return { data: rows, meta: { total: rows.length, count: rows.length, offset: 0, limit: AT_PAGE } }
  })
  http.route("/api/v1/reports/", reports)
  // The entityRef node view a picked run mounts resolves through these, once inserted.
  // `id` is a plain `string` field (not a literal), so the path here can't be matched
  // against the schema at the type level - an explicit status opts out, same as an error body.
  http.route(`/api/v1/runs/${RUN_CO2.id}`, RUN_CO2, 200)
  http.route(`/api/v1/runs/${RUN_OTHER.id}`, RUN_OTHER, 200)
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  routeAtItems(http, [RUN_CO2, RUN_OTHER], [NETWORK], [REPORT])
  useTabStore.setState({ projects: {}, activeProjectId: PROJECT_ID })
})

afterEach(() => {
  useTabStore.setState({ projects: {}, activeProjectId: null })
})

describe("AtMenu", () => {
  it("shows the Runs, Networks and Reports headings with the stubbed rows and their meta", async () => {
    setup()
    await openMenu()

    expect(screen.getByText("Runs")).toBeTruthy()
    expect(screen.getByText("Networks")).toBeTruthy()
    expect(screen.getByText("Reports")).toBeTruthy()
    const options = screen.getAllByRole("option")
    expect(options).toHaveLength(4)
    // "Running" also labels the RunStatusDot's own <svg><title>, so scope to the meta span.
    expect(screen.getByText("Running", { selector: "span" })).toBeTruthy()
    expect(screen.getByText("from run")).toBeTruthy()
    expect(screen.getByText(/^updated /)).toBeTruthy()
  })

  it("a run row's RunStatusDot renders", async () => {
    setup()
    await openMenu()

    expect(screen.getByRole("img", { name: "Running" })).toBeTruthy()
  })

  it("shows no menu for @ typed mid-word", async () => {
    setup()
    editor.commands.insertContent("a@b")

    expect(screen.queryByRole("listbox")).toBeNull()
  })

  it("typing @co2 refetches with a text filter and shows the matching run only", async () => {
    setup()
    await openMenu()

    editor.commands.insertContent("co2")

    await waitFor(() => expect(screen.getAllByRole("option")).toHaveLength(1))
    expect(screen.getByRole("option", { name: /co2-target\.yaml/ })).toBeTruthy()
    expect(screen.queryByText("Networks")).toBeNull()
    expect(screen.queryByText("Reports")).toBeNull()
    const runRequest = http.requests.findLast((r) => r.path === "/api/v1/runs/")
    expect(textQuery(runRequest!.url)).toBe("co2")
  })

  it("ArrowDown moves the highlight and Enter inserts an entityRef node after the preceding text", async () => {
    setup()
    editor.commands.insertContent("Capacities from ")
    await openMenu()

    const options = screen.getAllByRole("option")
    expect(options[0]).toHaveAttribute("aria-selected", "true")

    fireEvent.keyDown(pmDom(), { key: "ArrowDown" })
    await waitFor(() => expect(screen.getAllByRole("option")[1]).toHaveAttribute("aria-selected", "true"))

    fireEvent.keyDown(pmDom(), { key: "Enter" })
    await waitFor(() => expect(screen.queryByRole("listbox")).toBeNull())

    editor.commands.insertContent("Continuing.")
    expect(editorMarkdown(editor)).toBe(`Capacities from :run{id="${RUN_OTHER.id}"} Continuing.`)
  })

  it("Escape closes the menu and leaves the typed @ text", async () => {
    setup()
    await openMenu()

    fireEvent.keyDown(pmDom(), { key: "Escape" })

    await waitFor(() => expect(screen.queryByRole("listbox")).toBeNull())
    expect(editor.getText()).toBe("@")
  })

  it("one Backspace after the inserted node removes the whole reference", async () => {
    setup()
    editor.commands.insertContent("Capacities from ")
    await openMenu()
    await pickFirstOption()

    const { from, to } = entityRefSpan(editor)
    // One atomic delete removes the whole reference in a single step, unlike deleting
    // ordinary text which takes one Backspace per character.
    editor.commands.deleteRange({ from, to })

    const out = editorMarkdown(editor)
    expect(out).not.toContain(":run")
    expect(out).toContain("Capacities from")
  })
})

async function pickFirstOption() {
  const options = await screen.findAllByRole("option")
  await userEvent.click(options[0])
  await waitFor(() => expect(screen.queryByRole("listbox")).toBeNull())
}
