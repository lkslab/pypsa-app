/**
 * The workdir browser loads one directory per query and mounts a directory's
 * query only while it is expanded. What is pinned here is that laziness, no
 * child request until a directory opens and no polling of a closed one, plus
 * the per-directory error state, that only network files offer Promote, that
 * firing it sends the path and the run it came from, click-driven expansion
 * held locally by each mounted tree, and the empty states.
 */
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { stubFetch, testQueryClient, wrapper, type FetchStub, type RecordedRequest } from "@/test/query-harness"
import { WorkdirTree } from "./WorkdirTree"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const PROJECT_ID = "11111111-1111-1111-1111-111111111111"
const RUN_ID = "22222222-2222-2222-2222-222222222222"
const WORKDIR = `/api/v1/projects/${PROJECT_ID}/workdir`
const PROMOTE = `/api/v1/projects/${PROJECT_ID}/promote`
const WORKSPACE = `/api/v1/projects/${PROJECT_ID}/workspace`

let http: FetchStub

type Entry = { name: string; path: string; kind: "dir" | "file"; size?: number | null }

/** Stub the workdir route per directory. The harness matches on pathname only. */
const routeDirs = (byPath: Record<string, Entry[]>) =>
  http.route(WORKDIR, (request: RecordedRequest) => {
    const path = new URL(request.url).searchParams.get("path") ?? ""
    return { path, entries: byPath[path] ?? [] }
  })

const dirRequests = (path: string) =>
  http.requests.filter((r) => r.path === WORKDIR && (new URL(r.url).searchParams.get("path") ?? "") === path)

const mount = (
  props: { live?: boolean; runId?: string; openDiff?: (path: string) => void; canPromote?: boolean } = {},
) => {
  const client = testQueryClient()
  const Wrapper = wrapper(client)
  return render(
    <Wrapper>
      <WorkdirTree projectId={PROJECT_ID} {...props} />
    </Wrapper>,
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  http = stubFetch()
})

afterEach(() => {
  vi.useRealTimers()
})

describe("WorkdirTree", () => {
  it("renders the root with directories collapsed and no child requests", async () => {
    routeDirs({
      "": [
        { name: "results", path: "results", kind: "dir", size: null },
        { name: "config.yaml", path: "config.yaml", kind: "file", size: 100 },
      ],
      results: [{ name: "base.nc", path: "results/base.nc", kind: "file", size: 2048 }],
    })
    mount()

    expect(await screen.findByText("results")).toBeInTheDocument()
    expect(screen.getByText("config.yaml")).toBeInTheDocument()
    expect(screen.queryByText("base.nc")).not.toBeInTheDocument()
    expect(dirRequests("results")).toHaveLength(0)
  })

  it("opening a directory fetches it once and renders its children", async () => {
    routeDirs({
      "": [{ name: "results", path: "results", kind: "dir", size: null }],
      results: [{ name: "base.nc", path: "results/base.nc", kind: "file", size: 2048 }],
    })
    mount()

    await userEvent.click(await screen.findByText("results"))

    expect(await screen.findByText("base.nc")).toBeInTheDocument()
    expect(dirRequests("results")).toHaveLength(1)
  })

  it("closing a directory unmounts its rows and stops its polling, root keeps polling", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    routeDirs({
      "": [{ name: "results", path: "results", kind: "dir", size: null }],
      results: [{ name: "base.nc", path: "results/base.nc", kind: "file", size: 2048 }],
    })
    mount({ live: true })

    await userEvent.click(await screen.findByText("results"))
    await screen.findByText("base.nc")
    await userEvent.click(screen.getByText("results"))
    expect(screen.queryByText("base.nc")).not.toBeInTheDocument()

    const rootBefore = dirRequests("").length
    const resultsBefore = dirRequests("results").length
    await vi.advanceTimersByTimeAsync(5000)
    expect(dirRequests("").length).toBeGreaterThan(rootBefore)
    expect(dirRequests("results")).toHaveLength(resultsBefore)
  })

  it("starts collapsed again on remount, expansion does not survive unmount", async () => {
    routeDirs({
      "": [{ name: "results", path: "results", kind: "dir", size: null }],
      results: [{ name: "base.nc", path: "results/base.nc", kind: "file", size: 2048 }],
    })
    const first = mount()
    await userEvent.click(await screen.findByText("results"))
    await screen.findByText("base.nc")
    first.unmount()

    mount()

    await screen.findByText("results")
    expect(screen.queryByText("base.nc")).not.toBeInTheDocument()
  })

  it("keeps expansion independent across two mounted trees", async () => {
    routeDirs({
      "": [{ name: "results", path: "results", kind: "dir", size: null }],
      results: [{ name: "base.nc", path: "results/base.nc", kind: "file", size: 2048 }],
    })
    const client = testQueryClient()
    const Wrapper = wrapper(client)
    render(
      <Wrapper>
        <div data-testid="tree-a">
          <WorkdirTree projectId={PROJECT_ID} />
        </div>
        <div data-testid="tree-b">
          <WorkdirTree projectId={PROJECT_ID} />
        </div>
      </Wrapper>,
    )

    await screen.findAllByText("results")
    const treeA = screen.getByTestId("tree-a")
    const treeB = screen.getByTestId("tree-b")
    await userEvent.click(within(treeA).getByText("results"))

    expect(await within(treeA).findByText("base.nc")).toBeInTheDocument()
    expect(within(treeB).queryByText("base.nc")).not.toBeInTheDocument()
  })

  it("offers Promote only on network files and passes the path and run id", async () => {
    routeDirs({
      "": [
        { name: "base.nc", path: "base.nc", kind: "file", size: 2048 },
        { name: "base.h5", path: "base.h5", kind: "file", size: 2048 },
        { name: "base.xlsx", path: "base.xlsx", kind: "file", size: 2048 },
        { name: "config.yaml", path: "config.yaml", kind: "file", size: 100 },
      ],
    })
    http.route(PROMOTE, {
      id: "net-1",
      filename: "base.nc",
      created_at: "2026-01-01T00:00:00Z",
      project_id: PROJECT_ID,
      effective_role: "editor",
      record_missing: false,
    })
    mount({ runId: RUN_ID })
    await screen.findByText("base.nc")

    const yamlRow = screen.getByTitle("config.yaml")
    await userEvent.click(within(yamlRow).getByRole("button", { name: /actions/i }))
    expect(await screen.findByRole("menu")).toBeInTheDocument()
    expect(screen.queryByRole("menuitem", { name: /promote to network/i })).not.toBeInTheDocument()
    await userEvent.keyboard("{Escape}")

    for (const name of ["base.nc", "base.h5", "base.xlsx"]) {
      const row = screen.getByTitle(name)
      await userEvent.click(within(row).getByRole("button", { name: /actions/i }))
      expect(await screen.findByRole("menuitem", { name: /promote to network/i })).toBeInTheDocument()
      await userEvent.keyboard("{Escape}")
    }

    const row = screen.getByTitle("base.nc")
    await userEvent.click(within(row).getByRole("button", { name: /actions/i }))
    await userEvent.click(await screen.findByRole("menuitem", { name: /promote to network/i }))
    await waitFor(() => {
      const post = http.requests.find((r) => r.method === "POST" && r.path === PROMOTE)
      expect(post?.body).toMatchObject({ path: "base.nc", run_id: RUN_ID })
    })
  })

  it("omits the run id when mounted without one", async () => {
    routeDirs({ "": [{ name: "base.nc", path: "base.nc", kind: "file", size: 10 }] })
    http.route(PROMOTE, {
      id: "net-1",
      filename: "base.nc",
      created_at: "2026-01-01T00:00:00Z",
      project_id: PROJECT_ID,
      effective_role: "editor",
      record_missing: false,
    })
    mount()

    await userEvent.click(await screen.findByRole("button", { name: /actions for base\.nc/i }))
    await userEvent.click(await screen.findByRole("menuitem", { name: /promote to network/i }))
    await waitFor(() => {
      const post = http.requests.find((r) => r.method === "POST" && r.path === PROMOTE)
      expect(post?.body).toEqual({ path: "base.nc" })
    })
  })

  it("shows a retry inside a failed directory without touching the root", async () => {
    routeDirs({ "": [{ name: "broken", path: "broken", kind: "dir", size: null }] })
    mount()
    await screen.findByText("broken")

    // The next request is the opened directory's, and it fails.
    http.reply({ detail: "boom" }, 500)
    await userEvent.click(screen.getByText("broken"))

    // The child errored, the root row is still on screen.
    expect(await screen.findByRole("button", { name: /try again/i })).toBeInTheDocument()
    expect(screen.getByText("broken")).toBeInTheDocument()
  })

  it("offers the diff action on listed files and fires openDiff with the path", async () => {
    routeDirs({
      "": [
        { name: "config.yaml", path: "config.yaml", kind: "file", size: 100 },
        { name: "base.nc", path: "base.nc", kind: "file", size: 2048 },
      ],
    })
    const openDiff = vi.fn()
    mount({ openDiff })
    await screen.findByText("config.yaml")

    const netRow = screen.getByTitle("base.nc")
    await userEvent.click(within(netRow).getByRole("button", { name: /actions/i }))
    expect(await screen.findByRole("menuitem", { name: /open diff/i })).toBeInTheDocument()
    await userEvent.keyboard("{Escape}")

    const row = screen.getByTitle("config.yaml")
    await userEvent.click(within(row).getByRole("button", { name: /actions/i }))
    await userEvent.click(await screen.findByRole("menuitem", { name: /open diff/i }))
    expect(openDiff).toHaveBeenCalledWith("config.yaml")
  })

  it("shows an empty state for a project with no files", async () => {
    routeDirs({ "": [] })
    mount()
    expect(await screen.findByText(/no files yet/i)).toBeInTheDocument()
  })

  it("hides Promote on every network file when the caller cannot edit the project", async () => {
    routeDirs({
      "": [
        { name: "base.nc", path: "base.nc", kind: "file", size: 2048 },
        { name: "base.h5", path: "base.h5", kind: "file", size: 2048 },
        { name: "base.xlsx", path: "base.xlsx", kind: "file", size: 2048 },
      ],
    })
    mount({ canPromote: false })
    await screen.findByText("base.nc")

    for (const name of ["base.nc", "base.h5", "base.xlsx"]) {
      const row = screen.getByTitle(name)
      await userEvent.click(within(row).getByRole("button", { name: /actions/i }))
      expect(await screen.findByRole("menu")).toBeInTheDocument()
      expect(screen.queryByRole("menuitem", { name: /promote to network/i })).not.toBeInTheDocument()
      await userEvent.keyboard("{Escape}")
    }
  })

  it("names a failed clone, with its reason, instead of an empty tree", async () => {
    routeDirs({ "": [] })
    http.route(WORKSPACE, {
      status: "failed",
      workflow_url: null,
      error: "fatal: could not read Username for 'https://github.com'",
    })
    mount()
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Workflow clone failed: fatal: could not read Username for 'https://github.com'",
    )
    expect(screen.queryByText(/no files yet/i)).not.toBeInTheDocument()
  })

  it("says the workflow is being cloned while the workspace is pending", async () => {
    routeDirs({ "": [] })
    http.route(WORKSPACE, { status: "pending", workflow_url: "https://example.com/wf.git" })
    mount()
    expect(await screen.findByText(/cloning the workflow/i)).toBeInTheDocument()
  })

  it("shows an empty label inside an empty directory", async () => {
    routeDirs({ "": [{ name: "results", path: "results", kind: "dir", size: null }] })
    mount()
    await userEvent.click(await screen.findByText("results"))
    expect(await screen.findByText("Empty")).toBeInTheDocument()
  })
})
