/**
 * `entityRef`'s React node view, mounted through a real Tiptap editor. Resolution itself is
 * `ReferenceChip`'s own contract, covered by `ReferenceChip.test.tsx`. This
 * file only checks the node view wires an `entityRef` node to it and that a
 * real Backspace keypress right after the atom deletes it as one unit,
 * leaving the surrounding text intact.
 */
import { screen, fireEvent } from "@testing-library/react"
import { EditorContent } from "@tiptap/react"
import { afterEach, beforeEach, describe, expect, it } from "vitest"
import { renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { useTabStore } from "@/workspace"
import { editorMarkdown, newReportEditor } from "./doc/editor"

function pmDom(): HTMLElement {
  const el = document.querySelector(".ProseMirror")
  if (!el) throw new Error("editor not mounted")
  return el as HTMLElement
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  useTabStore.setState({ projects: {}, activeProjectId: "p1" })
})

afterEach(() => {
  useTabStore.setState({ projects: {}, activeProjectId: null })
})

function mount(markdown: string) {
  const editor = newReportEditor({ content: markdown, editable: true })
  const utils = renderApp(<EditorContent editor={editor} />, { stub: http })
  return { editor, ...utils }
}

const RUN_ID = "11111111-1111-4111-8111-111111111111"

describe("EntityRefNodeView", () => {
  it("renders a resolved run reference as a link with its configfile and href", async () => {
    http.route(`/api/v1/runs/${RUN_ID}`, {
      id: RUN_ID,
      status: "COMPLETED",
      study_id: null,
      workflow: "https://github.com/PyPSA/pypsa-eur",
      backend: { id: "b1", is_active: true, name: "local" },
      created_at: "2026-01-01T00:00:00Z",
      project_id: "p1",
      effective_role: "editor",
      has_config_snapshot: false,
      cancelling: false,
      monitored: false,
      keep: [],
      cost: { amount: 0, currency: "EUR", unpriced: [] },
      cancelled_for_budget: false,
      core_seconds: null,
      work: { up_to_date: false, jobs_computed: 0, cache_hits: 0 },
      configfile: "config/test/config.validator.yaml",
    })

    mount(`Capacities from :run{id="${RUN_ID}"} on the grid.`)

    const link = await screen.findByRole("link")
    expect(link).toHaveAttribute("href", `/projects/p1/runs/${RUN_ID}`)
    expect(link).toHaveTextContent("config/test/config.validator.yaml")
    expect(screen.getByText(/Capacities from/)).toBeInTheDocument()
    expect(screen.getByText(/on the grid\./)).toBeInTheDocument()
  })

  it("renders a 404 run id as a not-found span", async () => {
    http.route(`/api/v1/runs/${RUN_ID}`, { detail: "not found" }, 404)

    mount(`See :run{id="${RUN_ID}"} for details.`)

    expect(await screen.findByText(`Run ${RUN_ID.slice(0, 8)} not found`)).toBeInTheDocument()
    expect(screen.queryByRole("link")).toBeNull()
  })

  it("a real Backspace right after the node deletes it as one unit and leaves the surrounding text intact", async () => {
    http.route(`/api/v1/runs/${RUN_ID}`, {
      id: RUN_ID,
      status: "COMPLETED",
      study_id: null,
      workflow: "https://github.com/PyPSA/pypsa-eur",
      backend: { id: "b1", is_active: true, name: "local" },
      created_at: "2026-01-01T00:00:00Z",
      project_id: "p1",
      effective_role: "editor",
      has_config_snapshot: false,
      cancelling: false,
      monitored: false,
      keep: [],
      cost: { amount: 0, currency: "EUR", unpriced: [] },
      cancelled_for_budget: false,
      core_seconds: null,
      work: { up_to_date: false, jobs_computed: 0, cache_hits: 0 },
      configfile: "config/test/config.validator.yaml",
    })

    const md = `Capacities from :run{id="${RUN_ID}"} on the grid.`
    const { editor } = mount(md)
    await screen.findByRole("link")

    // Position right after the entityRef atom node. "Capacities from " is 17 chars, the
    // node itself counts as one position, and doc text starts at position 1.
    const afterNode = 1 + "Capacities from ".length + 1
    editor.commands.setTextSelection(afterNode)
    fireEvent.keyDown(pmDom(), { key: "Backspace" })

    const out = editorMarkdown(editor)
    expect(out).not.toContain(":run")
    expect(out).toContain("Capacities from")
    expect(out).toContain("on the grid.")
  })
})
