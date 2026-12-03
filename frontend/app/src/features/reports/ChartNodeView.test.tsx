/**
 * `chartDirective`'s React node view, mounted through a real Tiptap editor: the inline
 * definition goes to the render route against the editor's project, the server's detail
 * shows on a refusal, and a node without a usable definition says what is missing.
 */
import userEvent from "@testing-library/user-event"
import { act, screen, waitFor } from "@testing-library/react"
import { EditorContent } from "@tiptap/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { useActiveSessions } from "@/features/assistant"
import { fixture } from "@/features/charts/compilers/test-fixtures"
import type { ChartRenderResponse } from "@/lib/api/types"
import {
  PROJECT as PROJECT_RECORD,
  apiRequests,
  renderApp,
  routeProject,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import { newReportEditor } from "./doc/editor"

const setOption = vi.fn()
const init = vi.fn(() => ({
  setOption,
  dispose: vi.fn(),
  resize: vi.fn(),
  on: vi.fn(),
  off: vi.fn(),
  getDom: vi.fn(),
}))
vi.mock("echarts", () => ({ init, registerMap: vi.fn() }))
vi.mock("@/features/map/MapDialog", () => ({ default: () => null }))

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

afterEach(() => vi.clearAllMocks())

const PROJECT = "44444444-4444-4444-8444-444444444444"
const NET = "results/networks/base.record"
const DIRECTIVE = `::chart{source="statistics" form="bar" networks='["${NET}"]' query='{"metric":"installed_capacity"}' title="Mine"}`

const RENDERED: ChartRenderResponse = {
  ...fixture("statistics.bar"),
  directive: DIRECTIVE,
  networks: [{ id: NET, name: "Base case" }],
  title: "Capacity",
}

function mount(
  markdown: string,
  getReportName?: () => string | undefined,
  getReportSlug?: () => string | undefined,
) {
  const editor = newReportEditor({
    content: markdown,
    editable: true,
    projectId: PROJECT,
    getReportName,
    getReportSlug,
  })
  renderApp(<EditorContent editor={editor} />, { stub: http })
  return editor
}

describe("ChartNodeView map actions", () => {
  const GRID: ChartRenderResponse = { ...fixture("grid.cells"), directive: DIRECTIVE }

  it("shows Open on map and Add to map for an input payload in a named report", async () => {
    http.route("/api/v1/charts/render", GRID)
    routeProject(http, { ...PROJECT_RECORD, id: PROJECT })
    mount(DIRECTIVE, () => "Q3")
    expect(await screen.findByRole("button", { name: "Open on map" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Add to map" })).toBeInTheDocument()
  })

  it("shows only Open on map when the report has no name to caption with", async () => {
    http.route("/api/v1/charts/render", GRID)
    mount(DIRECTIVE)
    expect(await screen.findByRole("button", { name: "Open on map" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Add to map" })).not.toBeInTheDocument()
  })

  it("shows neither for a statistics payload", async () => {
    http.route("/api/v1/charts/render", RENDERED)
    mount(DIRECTIVE, () => "Q3")
    await screen.findByRole("button", { name: "Edit directive" })
    expect(screen.queryByRole("button", { name: "Open on map" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Add to map" })).not.toBeInTheDocument()
  })
})

describe("ChartNodeView", () => {
  it("renders from the inline definition via the render POST, framed by its attrs", async () => {
    http.route("/api/v1/charts/render", RENDERED)

    mount(DIRECTIVE)

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(apiRequests(http).find((r) => r.path === "/api/v1/charts/render")).toMatchObject({
      method: "POST",
      body: {
        project_id: PROJECT,
        definition: {
          source: "statistics",
          form: "bar",
          query: { metric: "installed_capacity" },
          networks: [NET],
        },
      },
    })
    // The lone node is selected, so its frame fields are inputs.
    expect(screen.getByLabelText("title")).toHaveValue("Mine")
    await waitFor(() =>
      expect(screen.getByLabelText("credit")).toHaveAttribute("placeholder", "Base case"),
    )
  })

  it("defaults the credit to the response's credit before the network names", async () => {
    http.route("/api/v1/charts/render", { ...RENDERED, credit: "Source: GADM" })

    mount(DIRECTIVE)

    await waitFor(() =>
      expect(screen.getByLabelText("credit")).toHaveAttribute("placeholder", "Source: GADM"),
    )
  })

  it("carries the facet attr into the render POST body", async () => {
    http.route("/api/v1/charts/render", RENDERED)

    mount(DIRECTIVE.replace(/\}$/, ' facet="network"}'))

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(apiRequests(http).find((r) => r.path === "/api/v1/charts/render")).toMatchObject({
      method: "POST",
      body: { definition: { facet: "network" } },
    })
  })

  it("shows the server's 404 detail naming the path", async () => {
    http.route("/api/v1/charts/render", { detail: `${NET} is no record in this project` }, 404)

    mount(DIRECTIVE)

    expect(await screen.findByRole("alert")).toHaveTextContent(`${NET} is no record`)
  })

  it("says what is missing from an incomplete definition and does not post", () => {
    mount(`::chart{source="statistics" form="bar" networks="not json"}`)

    expect(
      screen.getByText(/definition is incomplete: networks is not valid JSON/),
    ).toBeInTheDocument()
    expect(apiRequests(http).some((r) => r.path === "/api/v1/charts/render")).toBe(false)
  })

  it("flags a node with no source", () => {
    mount(`::chart{networks='["a"]'}`)
    expect(screen.getByText(/definition is incomplete: no source/)).toBeInTheDocument()
  })

  it("flags a node written without a form", () => {
    mount(`::chart{source="sankey" networks='["a"]'}`)
    expect(screen.getByText(/definition is incomplete: no form/)).toBeInTheDocument()
  })

  it("shows unknown attrs in the edit popover and writes them back on save", async () => {
    http.route("/api/v1/charts/render", RENDERED)
    const editor = mount(DIRECTIVE.slice(0, -1) + ' legacy="x"}')
    await waitFor(() => expect(setOption).toHaveBeenCalled())

    await userEvent.click(await screen.findByRole("button", { name: "Edit directive" }))
    const box = screen.getByLabelText("Chart directive")
    expect((box as HTMLTextAreaElement).value).toContain('legacy="x"')

    await userEvent.clear(box)
    await userEvent.click(box)
    await userEvent.paste(DIRECTIVE.slice(0, -1) + ' extra="y"}')
    await userEvent.click(screen.getByRole("button", { name: "Save" }))
    await waitFor(() => expect(screen.queryByLabelText("Chart directive")).toBeNull())
    expect(editor.getJSON().content?.[0].attrs?.params).toEqual({ extra: "y" })
  })

  it("edits the directive in place and rejects junk", async () => {
    http.route("/api/v1/charts/render", RENDERED)
    const editor = mount(DIRECTIVE)
    await waitFor(() => expect(setOption).toHaveBeenCalled())

    await userEvent.click(await screen.findByRole("button", { name: "Edit directive" }))
    const box = screen.getByLabelText("Chart directive")
    expect(box).toHaveValue(DIRECTIVE)

    await userEvent.clear(box)
    await userEvent.type(box, "junk")
    await userEvent.click(screen.getByRole("button", { name: "Save" }))
    expect(screen.getByRole("alert")).toHaveTextContent("not a ::chart")
    expect(screen.getByLabelText("Chart directive")).toBeInTheDocument()

    const renamed = "results/networks/renamed.record"
    await userEvent.clear(box)
    await userEvent.click(box)
    await userEvent.paste(DIRECTIVE.replace(NET, renamed))
    await userEvent.click(screen.getByRole("button", { name: "Save" }))
    await waitFor(() => expect(screen.queryByLabelText("Chart directive")).toBeNull())
    expect(editor.getJSON().content?.[0].attrs?.networks).toBe(`["${renamed}"]`)
  })
})

describe("ChartNodeView adjust action", () => {
  function selectChart(editor: ReturnType<typeof mount>, title: string) {
    editor.state.doc.descendants((node, pos) => {
      if (node.type.name === "chartDirective" && node.attrs.title === title) {
        // jsdom has no layout, so a mousedown on the pill would make ProseMirror re-select the first node.
        editor.view.posAtCoords = () => ({ pos, inside: pos })
        act(() => {
          editor.chain().focus().setNodeSelection(pos).run()
        })
      }
    })
  }

  async function adjust(editor: ReturnType<typeof mount>, title: string) {
    selectChart(editor, title)
    await screen.findByRole("button", { name: "Adjust in chat" })
    await userEvent.click(screen.getByRole("button", { name: "Adjust in chat" }))
    await userEvent.type(await screen.findByLabelText("What to change"), "group by carrier{Enter}")
  }

  const line = (title: string) => `::chart{source="statistics" form="bar" title="${title}"}`

  beforeEach(() => {
    useActiveSessions.setState({ pendingMessage: {} })
    http.route("/api/v1/charts/render", RENDERED)
  })

  it("sends the report format with the ordinal of the second chart", async () => {
    const editor = mount(
      `${line("One")}\n\n${line("Two")}`,
      () => "Q3",
      () => "q3-report",
    )
    await adjust(editor, "Two")
    expect(useActiveSessions.getState().pendingMessage[PROJECT]).toBe(
      'Adjust the chart "Two" in report Q3 (report q3-report, chart 2): group by carrier',
    )
  })

  it("counts a chart inside a row", async () => {
    const md = `${line("One")}\n\n:::row\n\n${line("Two")}\n\n${line("Three")}\n\n:::`
    const editor = mount(
      md,
      () => "Q3",
      () => "q3-report",
    )
    await adjust(editor, "Three")
    expect(useActiveSessions.getState().pendingMessage[PROJECT]).toBe(
      'Adjust the chart "Three" in report Q3 (report q3-report, chart 3): group by carrier',
    )
  })

  it("shows no action without a report slug", async () => {
    const editor = mount(line("One"), () => "Q3")
    selectChart(editor, "One")
    await screen.findByRole("button", { name: "Edit directive" })
    expect(screen.queryByRole("button", { name: "Adjust in chat" })).not.toBeInTheDocument()
  })
})
