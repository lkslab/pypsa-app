/**
 * The `@`-triggered reference picker, exercised on a real mounted editor via
 * real `keydown` events on the ProseMirror DOM node, since
 * `@tiptap/suggestion`'s `handleKeyDown` is a view prop unreachable through
 * the editor's command API. The rows come from `useAtItems` over the stubbed
 * list endpoints, read through a ref the way `useReportDoc` wires it.
 */
import { screen, waitFor, fireEvent } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import type { Editor } from "@tiptap/core"
import { EditorContent } from "@tiptap/react"
import { useEffect, useRef, useState } from "react"
import { afterEach, beforeEach, describe, expect, it } from "vitest"
import { apiRequests, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { useTabStore } from "@/workspace"
import type { NetworkEntry, ReportListItem, RunResponse } from "@/lib/api/types"
import { AT_PAGE, useAtItems, type AtItem } from "./at-items"
import { editorMarkdown, newReportEditor } from "./doc/editor"
import { ENTITY_REF_NAME } from "./doc/entity-ref-node"

Range.prototype.getClientRects = () =>
  ({ length: 0, item: () => null, [Symbol.iterator]: [][Symbol.iterator] }) as never
Range.prototype.getBoundingClientRect = () => new DOMRect()

let editor: Editor

const PROJECT_ID = "p1"

let atItems: (query: string) => AtItem[] = () => []

function Harness() {
  const items = useAtItems(PROJECT_ID)
  const itemsRef = useRef(items)
  useEffect(() => {
    itemsRef.current = items
    atItems = items
  })
  const [instance] = useState(() =>
    newReportEditor({
      content: "",
      editable: true,
      atPicker: { getItems: () => itemsRef.current },
    }),
  )
  useEffect(() => {
    editor = instance
    return () => instance.destroy()
  }, [instance])
  return <EditorContent editor={instance} />
}

/** Mounts the editor and waits for the three lists to land, so the first `@` has rows. */
const setup = async () => {
  atItems = () => []
  renderApp(<Harness />, { stub: http })
  await waitFor(() => expect(atItems("")).toHaveLength(4))
}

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

const RUN_CO2: RunResponse = {
  id: "11111111-1111-4111-8111-111111111111",
  project_id: PROJECT_ID,
  effective_role: "editor",
  backend: { id: "b1", name: "local", is_active: true },
  configfile: "config/co2-target.yaml",
  workflow: "https://github.com/PyPSA/pypsa-eur",
  status: "RUNNING",
  study_id: null,
  created_at: "2026-01-01T00:00:00Z",
  has_config_snapshot: false,
  cancelling: false,
  monitored: false,
  keep: [],
  cost: { amount: 0, currency: "EUR", unpriced: [] },
  cancelled_for_budget: false,
  core_seconds: null,
  work: { up_to_date: false, jobs_computed: 0, cache_hits: 0 },
}

const RUN_OTHER: RunResponse = {
  ...RUN_CO2,
  id: "22222222-2222-4222-8222-222222222222",
  configfile: "config/baseline.yaml",
  status: "COMPLETED",
}

const NETWORK: NetworkEntry = {
  path: "n1",
  name: "Base scenario",
  state: "ready",
  origin: "workflow",
  run_id: RUN_CO2.id,
}

const REPORT: ReportListItem = {
  id: "rep1",
  project_id: PROJECT_ID,
  effective_role: "editor",
  name: "Weekly summary",
  slug: "overview",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
}

/** Routes the three list endpoints `useAtItems` reads, all plain standing lists: the picker
 *  filters every kind client-side. */
function routeAtItems(
  http: FetchStub,
  runs: RunResponse[],
  networks: NetworkEntry[],
  reports: ReportListItem[],
) {
  http.route("/api/v1/runs/", {
    data: runs,
    meta: { total: runs.length, count: runs.length, offset: 0, limit: AT_PAGE },
  })
  http.route(`/api/v1/projects/${PROJECT_ID}/networks`, { data: networks })
  http.route("/api/v1/reports/", reports)
  // The entityRef node view a picked run mounts resolves through these, once inserted.
  // `id` is a plain `string` field, not a literal, so the path can't be matched against
  // the schema at the type level, an explicit status opts out, same as an error body.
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
    await setup()
    await openMenu()

    expect(screen.getByText("Runs")).toBeTruthy()
    expect(screen.getByText("Networks")).toBeTruthy()
    expect(screen.getByText("Reports")).toBeTruthy()
    const options = screen.getAllByRole("option")
    expect(options).toHaveLength(4)
    // `Running` also labels the RunStatusDot's own <svg><title>, so scope to the meta span.
    expect(screen.getByText("Running", { selector: "span" })).toBeTruthy()
    expect(screen.getByText("from run")).toBeTruthy()
    expect(screen.getByText(/ago$/)).toBeTruthy()
  })

  it("a run row's RunStatusDot renders", async () => {
    await setup()
    await openMenu()

    expect(screen.getByRole("img", { name: "Running" })).toBeTruthy()
  })

  it("shows no menu for @ typed mid-word", async () => {
    await setup()
    editor.commands.insertContent("a@b")

    expect(screen.queryByRole("listbox")).toBeNull()
  })

  it("typing @co2 filters client-side and shows the matching run only", async () => {
    await setup()
    await openMenu()

    editor.commands.insertContent("co2")

    await waitFor(() => expect(screen.getAllByRole("option")).toHaveLength(1))
    expect(screen.getByRole("option", { name: /co2-target\.yaml/ })).toBeTruthy()
    expect(screen.queryByText("Networks")).toBeNull()
    expect(screen.queryByText("Reports")).toBeNull()
    expect(apiRequests(http).filter((r) => r.path === "/api/v1/runs/")).toHaveLength(1)
  })

  it("ArrowDown moves the highlight and Enter inserts an entityRef node after the preceding text", async () => {
    await setup()
    editor.commands.insertContent("Capacities from ")
    await openMenu()

    const options = screen.getAllByRole("option")
    expect(options[0]).toHaveAttribute("aria-selected", "true")

    fireEvent.keyDown(pmDom(), { key: "ArrowDown" })
    await waitFor(() =>
      expect(screen.getAllByRole("option")[1]).toHaveAttribute("aria-selected", "true"),
    )

    fireEvent.keyDown(pmDom(), { key: "Enter" })
    await waitFor(() => expect(screen.queryByRole("listbox")).toBeNull())

    editor.commands.insertContent("Continuing.")
    expect(editorMarkdown(editor)).toBe(`Capacities from :run{id="${RUN_OTHER.id}"} Continuing.`)
  })

  it("Escape closes the menu and leaves the typed @ text", async () => {
    await setup()
    await openMenu()

    fireEvent.keyDown(pmDom(), { key: "Escape" })

    await waitFor(() => expect(screen.queryByRole("listbox")).toBeNull())
    expect(editor.getText()).toBe("@")
  })

  it("one real Backspace right after the chip (before the trailing space) removes the whole reference", async () => {
    await setup()
    editor.commands.insertContent("Capacities from ")
    await openMenu()
    await pickFirstOption()

    // The plan's insert leaves the cursor after the trailing space it adds past the chip;
    // move it back to right after the node itself before backspacing once.
    const { to } = entityRefSpan(editor)
    editor.commands.setTextSelection(to)
    fireEvent.keyDown(pmDom(), { key: "Backspace" })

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
