/**
 * `chartDirective`'s React node view, mounted through a real Tiptap editor: the inline
 * definition goes to the render route against the editor's project, the server's detail
 * shows on a refusal, and a node without a usable definition says what is missing.
 */
import userEvent from "@testing-library/user-event"
import { render, screen, waitFor } from "@testing-library/react"
import { EditorContent } from "@tiptap/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { ChartRenderResponse } from "@/lib/api/client"
import { stubFetch, testQueryClient, wrapper } from "@/test/query-harness"
import { newReportEditor } from "./doc/editor"

const setOption = vi.fn()
const init = vi.fn(() => ({ setOption, dispose: vi.fn(), resize: vi.fn(), on: vi.fn(), off: vi.fn() }))
vi.mock("echarts", () => ({ init, registerMap: vi.fn() }))
vi.mock("echarts/theme/dark", () => ({}))

afterEach(() => vi.clearAllMocks())

const PROJECT = "44444444-4444-4444-8444-444444444444"
const NET = "results/networks/base.record"
const DIRECTIVE = `::chart{source="statistics" form="bar" networks='["${NET}"]' query='{"metric":"installed_capacity"}' title="Mine"}`

const RENDERED: ChartRenderResponse = {
  definition: { source: "statistics", form: "bar", query: { metric: "installed_capacity" }, networks: [NET] },
  directive: DIRECTIVE,
  lint: { facet: null, notes: [], panels: 1, points: 1, series: null, series_count: 1, unit: null, x: null },
  networks: [{ id: NET, name: "Base case" }],
  title: "Capacity",
  spec: { source: "statistics", form: "bar", height: 300, option: { series: [{ type: "bar", name: "Gas", data: [1] }] } },
}

function mount(markdown: string) {
  const editor = newReportEditor({ content: markdown, editable: true, projectId: PROJECT })
  render(<EditorContent editor={editor} />, { wrapper: wrapper(testQueryClient()) })
  return editor
}

describe("ChartNodeView", () => {
  it("renders from the inline definition via the render POST, framed by its attrs", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", RENDERED)

    mount(DIRECTIVE)

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(http.requests.find((r) => r.path === "/api/v1/charts/render")).toMatchObject({
      method: "POST",
      body: {
        project_id: PROJECT,
        source: "statistics",
        form: "bar",
        query: { metric: "installed_capacity" },
        networks: [NET],
      },
    })
    // The lone node is selected, so its frame fields are inputs.
    expect(screen.getByLabelText("title")).toHaveValue("Mine")
    await waitFor(() => expect(screen.getByLabelText("credit")).toHaveAttribute("placeholder", "Base case"))
  })

  it("carries the facet attr into the render POST body", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", RENDERED)

    mount(DIRECTIVE.replace(/\}$/, ' facet="network"}'))

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(http.requests.find((r) => r.path === "/api/v1/charts/render")).toMatchObject({
      method: "POST",
      body: { facet: "network" },
    })
  })

  it("shows the server's 404 detail naming the path", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", { detail: `${NET} is no record in this project` }, 404)

    mount(DIRECTIVE)

    expect(await screen.findByRole("alert")).toHaveTextContent(`${NET} is no record`)
  })

  it("says what is missing from an incomplete definition and does not post", () => {
    const http = stubFetch()

    mount(`::chart{source="statistics" networks="not json"}`)

    expect(screen.getByText(/definition is incomplete: networks is not valid JSON/)).toBeInTheDocument()
    expect(http.requests.some((r) => r.path === "/api/v1/charts/render")).toBe(false)
  })

  it("flags a node with no source", () => {
    stubFetch()
    mount(`::chart{networks='["a"]'}`)
    expect(screen.getByText(/definition is incomplete: no source/)).toBeInTheDocument()
  })

  it("shows unknown attrs in the edit popover and writes them back on save", async () => {
    const http = stubFetch()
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
    const http = stubFetch()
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
