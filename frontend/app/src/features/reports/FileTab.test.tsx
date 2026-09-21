/**
 * The read-only file tab: a `.md` path renders through the same Tiptap
 * renderer a report uses, with no editing surface; anything else dumps as
 * preformatted text. Reachable by URL only, so `useParams` (not a fetched
 * artifact's own `project_id`) is where the project id comes from — the
 * harness mounts a matching `<Route>` the same way `WorkspaceTitle.test.tsx`
 * does. A plot directive inside the markdown gets the same contexts a report
 * tab gives its node views, since the project id is already in the URL.
 */
import { render, screen, waitFor } from "@testing-library/react"
import { MemoryRouter, Route, Routes } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { TabProvider } from "@/stores/tab-providers"
import type { TabEntry } from "@/stores/tabs"
import { stubFetch, testQueryClient, type FetchStub, type RecordedRequest } from "@/test/query-harness"
import FileTab from "./FileTab"

Range.prototype.getClientRects = () =>
  ({ length: 0, item: () => null, [Symbol.iterator]: [][Symbol.iterator] }) as never
Range.prototype.getBoundingClientRect = () => new DOMRect()

const setOption = vi.fn()
const init = vi.fn(() => ({ setOption, dispose: vi.fn(), resize: vi.fn() }))
vi.mock("echarts", () => ({ init }))
vi.mock("echarts/theme/dark", () => ({}))

let http: FetchStub

const PROJECT_ID = "p1"
const workdirFile = (path: string) => `/api/v1/projects/${PROJECT_ID}/workdir/${path}`

/**
 * Bypasses the harness's `route()` for one exact path, so a raw `text/plain`
 * body comes back the way the real `StreamingResponse` does. `route()` always
 * JSON.stringifies its body before handing it to `Response`, which would turn
 * every real newline into a literal two-character `\n` escape instead —
 * fine for the diff-file endpoint's loose substring checks, not for asserting
 * this file's markdown actually split into separate blocks.
 */
function routeText(pathname: string, text: string) {
  const inner = globalThis.fetch as typeof fetch
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: Request | string, requestInit?: RequestInit) => {
      const request = typeof input === "string" ? new Request(input, requestInit) : input
      if (new URL(request.url).pathname === pathname) {
        return new Response(text, { status: 200, headers: { "content-type": "text/plain" } })
      }
      return inner(request, requestInit)
    }),
  )
}

function mount(path: string) {
  const entry: TabEntry = { key: `file:${path}`, desc: { kind: "file", path }, state: {} }
  return render(
    <MemoryRouter initialEntries={[`/projects/${PROJECT_ID}/files/whatever`]}>
      <QueryClientProvider client={testQueryClient()}>
        <Routes>
          <Route
            path="/projects/:projectId/*"
            element={
              <TabProvider groupId="g1" entry={entry} isFocused>
                <FileTab />
              </TabProvider>
            }
          />
        </Routes>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

beforeEach(() => {
  http = stubFetch()
})

afterEach(() => {
  vi.clearAllMocks()
})

describe("FileTab", () => {
  it("renders a markdown file's blocks with no editing surface", async () => {
    routeText(workdirFile("docs/readme.md"), "# Title\n\nBody text.")
    mount("docs/readme.md")

    expect(await screen.findByRole("heading", { name: "Title", level: 1 })).toBeInTheDocument()
    expect(screen.getByText("Body text.")).toBeInTheDocument()
    expect(document.querySelector(".ProseMirror")).toHaveAttribute("contenteditable", "false")
    // None of ReportEditor's authoring chrome exists here: no title input, no
    // save/autosave indicator.
    expect(document.querySelector("input")).not.toBeInTheDocument()
    expect(screen.queryByText(/saved|saving/i)).not.toBeInTheDocument()
    // ContentDropZone (the tab root's parent) is a plain overflow-hidden
    // block, not a flex container, so the tab's own root has to size and
    // scroll itself — the same classes RunTab/ChangesTab/ReportEditor carry.
    expect(document.querySelector(".ProseMirror")!.closest(".overflow-y-auto")).toHaveClass(
      "h-full",
      "min-h-0",
      "overflow-y-auto",
    )
  })

  it("renders a non-markdown file as preformatted text, never through the editor", async () => {
    routeText(workdirFile("config/values.yaml"), "run:\n  co2limit: 0\n")
    mount("config/values.yaml")

    const pre = await screen.findByText(/co2limit: 0/)
    expect(pre.tagName).toBe("PRE")
    expect(document.querySelector(".ProseMirror")).not.toBeInTheDocument()
    expect(pre.closest(".overflow-y-auto")).toHaveClass("h-full", "min-h-0", "overflow-y-auto")
  })

  it("surfaces the load error in place", async () => {
    http.route(workdirFile("docs/missing.md"), { detail: "File not found: docs/missing.md" }, 404)
    mount("docs/missing.md")

    const message = await screen.findByText(/File not found: docs\/missing\.md/)
    expect(message.closest(".overflow-y-auto")).toHaveClass("h-full", "min-h-0", "overflow-y-auto")
  })

  it("requests the file inline as text, preserving a nested path raw", async () => {
    http.route(workdirFile("docs/sub/deep.md"), "hello", 200)
    mount("docs/sub/deep.md")

    await waitFor(() =>
      expect(http.requests.some((r) => r.path === workdirFile("docs/sub/deep.md"))).toBe(true),
    )
    const req = http.requests.find((r) => r.path === workdirFile("docs/sub/deep.md"))!
    expect(new URL(req.url).searchParams.get("format")).toBe("text")
  })

  it("mounts a plot directive's contexts, the project id already in the URL", async () => {
    const networkId = "11111111-1111-1111-1111-111111111111"
    http.route("/api/v1/plots/kinds", {
      kinds: [
        {
          name: "capacity",
          title: "Capacity",
          needs_results: true,
          chart_types: ["bar"],
          default_chart: "bar",
          params: [],
          frame_defaults: { title: "Capacity", subtitle: null, unit: "MW" },
        },
      ],
    })
    http.route(
      `/api/v1/networks/${networkId}`,
      {
        id: networkId,
        filename: "base.nc",
        name: "Base",
        created_at: "2026-01-01T00:00:00Z",
        project_id: PROJECT_ID,
        effective_role: "editor",
        record_missing: false,
      },
      200,
    )
    http.route(
      `/api/v1/networks/${networkId}/components/Carrier`,
      { columns: [], component: "Carrier", data: [], dtypes: {}, index: [], limit: 500, offset: 0, total: 0 },
      200,
    )
    http.route("/api/v1/plots/batch", (request: RecordedRequest) => {
      const body = request.body as { specs: { key: string }[] }
      const results: Record<string, unknown> = {}
      for (const spec of body.specs) {
        results[spec.key] = {
          ok: {
            kind: "capacity",
            network_id: networkId,
            chart: "bar",
            params: {},
            option: { series: [{ type: "bar", name: "Gas", data: [1] }] },
            frame: { columns: ["a"], rows: [[1]] },
            frame_defaults: { title: "Capacity", subtitle: null, unit: "MW" },
          },
        }
      }
      return { results }
    })
    routeText(workdirFile("docs/report.md"), `::plot{kind="capacity" network="${networkId}"}`)

    mount("docs/report.md")

    // usePlotRender throws outright without a PlotDataProvider ancestor — the
    // whole tree would white-screen rather than render. Reaching echarts'
    // init proves FileTab mounts one, the same way ReportTab does.
    await waitFor(() => expect(init).toHaveBeenCalled())
  })
})
