/**
 * The Changes tab lists the cumulative workflow diff and expands each file to its
 * patch. Pinned here. The summary rows render from /diff, expanding a file fetches
 * its patch against the summary's tree pair and hands it to the diff view, and the
 * empty and no-workspace states.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { LIST_META, RUN, stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { TabProvider } from "@/stores/tab-providers"
import { useTabStore, type TabEntry } from "@/stores/tabs"
import ChangesTab from "./ChangesTab"

// @pierre/diffs highlights and virtualizes, neither of which jsdom runs, so the
// stand-in echoes the patch string the tab wires up.
vi.mock("@pierre/diffs/react", () => ({
  PatchDiff: ({ patch }: { patch: string }) => <div data-testid="patch">{patch}</div>,
}))

const PROJECT_ID = "11111111-1111-1111-1111-111111111111"
const DIFF = `/api/v1/projects/${PROJECT_ID}/diff`
const DIFF_FILE = `/api/v1/projects/${PROJECT_ID}/diff/file`
const WORKDIR = `/api/v1/projects/${PROJECT_ID}/workdir`
const RUNS = "/api/v1/runs/"
const DEVIATIONS = `/api/v1/projects/${PROJECT_ID}/config/deviations`

let http: FetchStub

/** Reads the live tab entry so an expansion write re-renders the tab. */
function Harness() {
  const entry = useTabStore((s) => s.projects[PROJECT_ID]?.groups[0].entries[0])
  if (!entry) return null
  return (
    <TabProvider groupId="g1" entry={entry} isFocused>
      <ChangesTab />
    </TabProvider>
  )
}

const mount = () => {
  const entry: TabEntry = { key: "changes", desc: { kind: "changes" }, state: {} }
  useTabStore.setState({
    activeProjectId: PROJECT_ID,
    projects: { [PROJECT_ID]: { groups: [{ id: "g1", entries: [entry], activeKey: "changes" }], focusedGroupId: "g1" } },
  })
  render(
    <MemoryRouter>
      <QueryClientProvider client={testQueryClient()}>
        <Harness />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

beforeEach(() => {
  http = stubFetch()
  useTabStore.setState({ projects: {}, activeProjectId: null })
})

afterEach(() => {
  vi.clearAllMocks()
})

describe("ChangesTab", () => {
  it("renders the summary header and file rows", async () => {
    http.route(DIFF, {
      base_sha: "abcdef1234567890",
      from_tree: "tree-from",
      to_tree: "tree-to",
      files: [
        { path: "config/config.yaml", status: "modified", additions: 3, deletions: 1 },
        { path: "scripts/new.py", status: "added", additions: 10, deletions: 0 },
      ],
    })
    mount()

    expect(await screen.findByText("abcdef12")).toBeInTheDocument()
    expect(screen.getByText("2 files changed")).toBeInTheDocument()
    expect(screen.getByText("config/config.yaml")).toBeInTheDocument()
    expect(screen.getByText("scripts/new.py")).toBeInTheDocument()
    expect(screen.getByText("+3")).toBeInTheDocument()
    expect(screen.getByRole("img", { name: "Modified" })).toBeInTheDocument()
  })

  it("expands a file and shows its patch fetched against the tree pair", async () => {
    http.route(DIFF, {
      base_sha: "abcdef1234567890",
      from_tree: "tree-from",
      to_tree: "tree-to",
      files: [{ path: "config/config.yaml", status: "modified", additions: 3, deletions: 1 }],
    })
    // The diff-file endpoint serves text/plain, outside the JSON schema check.
    http.route(DIFF_FILE, "@@ -1 +1 @@\n-old\n+new", 200)
    mount()

    await userEvent.click(await screen.findByText("config/config.yaml"))

    const patch = await screen.findByTestId("patch")
    expect(patch).toHaveTextContent("+new")

    const req = http.requests.find((r) => r.path === DIFF_FILE)
    const url = new URL(req!.url)
    expect(url.searchParams.get("path")).toBe("config/config.yaml")
    expect(url.searchParams.get("from")).toBe("tree-from")
    expect(url.searchParams.get("to")).toBe("tree-to")
  })

  it("shows an empty state when nothing changed", async () => {
    http.route(DIFF, { base_sha: "abcdef1234567890", from_tree: "t", to_tree: "t", files: [] })
    mount()
    expect(await screen.findByText(/no changes since ground truth/i)).toBeInTheDocument()
  })

  it("tells the user when the project has no workspace", async () => {
    http.route(DIFF, { detail: "no workspace" }, 404)
    mount()
    expect(await screen.findByText(/this project has no workspace yet/i)).toBeInTheDocument()
    // A missing workspace is not a failed read, so there is nothing to retry.
    expect(screen.queryByRole("button", { name: /try again/i })).not.toBeInTheDocument()
  })

  it("offers a retry when the diff fails rather than reading as empty", async () => {
    http.route(DIFF, { detail: "boom" }, 500)
    mount()
    // The diff query retries a non-404 once, with a second of backoff first.
    expect(await screen.findByText(/could not load/i, {}, { timeout: 3000 })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /try again/i })).toBeInTheDocument()
    expect(screen.queryByText(/no workspace yet/i)).not.toBeInTheDocument()
  })
})

describe("ChangesTab config lens", () => {
  const run = (over: Partial<typeof RUN> = {}) => ({
    ...RUN,
    id: "r1",
    workflow: "pypsa-eur",
    status: "COMPLETED" as const,
    project_id: PROJECT_ID,
    configfile: "config/test.yaml",
    backend: { id: "b1", name: "cluster", is_active: true },
    has_config_snapshot: true,
    ...over,
  })

  it("lists yaml candidates, defaults to the latest run's configfile and renders deviations", async () => {
    http.route(DIFF, { base_sha: "abc", from_tree: "t", to_tree: "t", files: [] })
    http.route(WORKDIR, (request) => {
      const path = new URL(request.url).searchParams.get("path") ?? ""
      const byPath: Record<string, unknown[]> = {
        "": [
          { name: "config", path: "config", kind: "dir", size: null },
          { name: "run.py", path: "run.py", kind: "file", size: 10 },
          { name: "base.nc", path: "base.nc", kind: "file", size: 10 },
        ],
        config: [
          { name: "test.yaml", path: "config/test.yaml", kind: "file", size: 10 },
          { name: "other.yml", path: "config/other.yml", kind: "file", size: 10 },
        ],
      }
      return { path, entries: byPath[path] ?? [] }
    })
    http.route(RUNS, { data: [run()], meta: LIST_META })
    http.route(DEVIATIONS, {
      base_sha: "abcdef1234",
      configfile: "config/test.yaml",
      default_config_path: "config/default.yaml",
      deviations: [{ path: "solving.solver.name", default: "glpk", current: "gurobi" }],
    })
    mount()

    await userEvent.click(await screen.findByRole("button", { name: /config/i }))

    // The picker defaulted to the latest run's configfile and fetched its deviations.
    expect(await screen.findByText("solving.solver.name")).toBeInTheDocument()
    expect(screen.getByText('"gurobi"')).toBeInTheDocument()

    // The deviations request carried the checkout-relative configfile.
    const req = http.requests.find((r) => r.path === DEVIATIONS)
    expect(new URL(req!.url).searchParams.get("configfile")).toBe("config/test.yaml")

    // Only the tree's yaml files are offered as candidates.
    await userEvent.click(screen.getByRole("combobox", { name: /config file to compare/i }))
    expect(await screen.findByRole("option", { name: "config/other.yml" })).toBeInTheDocument()
    expect(screen.queryByRole("option", { name: /run\.py/ })).not.toBeInTheDocument()
    expect(screen.queryByRole("option", { name: /base\.nc/ })).not.toBeInTheDocument()
  })

  it("keeps a configfile from outside the scanned spots pickable", async () => {
    http.route(DIFF, { base_sha: "abc", from_tree: "t", to_tree: "t", files: [] })
    http.route(WORKDIR, (request) => {
      const path = new URL(request.url).searchParams.get("path") ?? ""
      return { path, entries: [] }
    })
    // The latest run used a nested config the root/config scan never lists.
    http.route(RUNS, { data: [run({ configfile: "config/test/nested.yaml" })], meta: LIST_META })
    http.route(DEVIATIONS, {
      base_sha: "abcdef1234",
      configfile: "config/test/nested.yaml",
      default_config_path: "config/default.yaml",
      deviations: [],
    })
    mount()

    await userEvent.click(await screen.findByRole("button", { name: /config/i }))

    await userEvent.click(await screen.findByRole("combobox", { name: /config file to compare/i }))
    expect(await screen.findByRole("option", { name: "config/test/nested.yaml" })).toBeInTheDocument()
  })
})
