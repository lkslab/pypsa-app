/**
 * The report surface reads as a lens like networks: one IdentityBar with a
 * Read/Live/Source LensToggle, and the mode projected to the tab (so a shared
 * "read view" link round-trips) rather than kept in local state. What is pinned
 * here is who sees the toggle, that a click writes the mode through, and that a
 * seeded mode lands on the right lens.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { AuthProvider } from "@/stores/auth"
import { useDirtyStore } from "@/stores/dirty"
import { clearStash } from "@/stores/report-drafts"
import { TabProvider } from "@/stores/tab-context"
import { useTabStore, type TabEntry } from "@/stores/tabs"
import { stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import type { ReportResponse } from "./blocks"
import ReportView from "./ReportView"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

// CodeMirror needs a real layout jsdom has no answer for, and the surface's
// contract with it is only the mode it hands over, so the stub says the mode.
vi.mock("./ReportEditor", () => ({
  ReportEditor: ({ mode }: { mode: string }) => <div data-testid="report-editor">editor:{mode}</div>,
}))

// The reading view's own content is exercised elsewhere. Here it only stands
// for "read mode is on screen".
vi.mock("./ReportDocument", () => ({
  ReportDocument: ({ reportName }: { reportName: string }) => (
    <div data-testid="report-document">{reportName}</div>
  ),
}))

let http: FetchStub

const report = (partial: Partial<ReportResponse> = {}): ReportResponse => ({
  id: "r1",
  name: "Overview",
  owner: { id: "u1", username: "ada" },
  network_ids: [],
  content: { sections: [{ id: "s1", title: "Intro", blocks: [] }] },
  created_at: "2026-08-04T10:00:00",
  updated_at: "2026-08-04T10:00:00",
  ...partial,
})

const entryOf = (reportId: string) => {
  const slice = useTabStore.getState().projects.p1
  return slice?.groups[0].entries.find((e) => e.key === `report:${reportId}`)
}

/** Reads the live tab entry from the store, so a mode write re-renders the view. */
function ReportHarness({ reportId }: { reportId: string }) {
  const entry = useTabStore((s) =>
    s.projects.p1?.groups[0].entries.find((e) => e.key === `report:${reportId}`),
  )
  if (!entry) return null
  return (
    <TabProvider groupId="g1" entry={entry} isFocused>
      <ReportView reportId={reportId} unavailable={(error) => <div>unavailable {String(error)}</div>} />
    </TabProvider>
  )
}

const setup = ({
  owner = "ada",
  me = "ada",
  state = {} as Record<string, unknown>,
} = {}) => {
  http.route("/api/v1/version/", {
    version: "1.0.0",
    mode: "server",
    auth_enabled: true,
    runs_enabled: false,
  })
  http.route("/api/v1/auth/me", { username: me, role: "user", permissions: [] })
  http.route("/api/v1/reports/r1", report({ owner: { id: "o1", username: owner } }))

  const entry: TabEntry = { key: "report:r1", desc: { kind: "report", reportId: "r1" }, state }
  useTabStore.setState({
    activeProjectId: "p1",
    projects: { p1: { groups: [{ id: "g1", entries: [entry], activeKey: "report:r1" }], focusedGroupId: "g1" } },
  })

  render(
    <MemoryRouter>
      <QueryClientProvider client={testQueryClient()}>
        <AuthProvider>
          <ReportHarness reportId="r1" />
        </AuthProvider>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

beforeEach(() => {
  http = stubFetch()
  clearStash("r1")
  useDirtyStore.setState({ keys: {} })
  useTabStore.setState({ projects: {}, activeProjectId: null })
})

describe("ReportView", () => {
  it("gives the writer the Read/Live/Source lens", async () => {
    setup()
    expect(await screen.findByRole("button", { name: "Read" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Live" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Source" })).toBeInTheDocument()
  })

  it("gives the non-writer no toggle and forces the reading view", async () => {
    setup({ owner: "bob", me: "ada" })
    expect(await screen.findByTestId("report-document")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Source" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Live" })).not.toBeInTheDocument()
  })

  it("switches to source and writes the mode through to the tab", async () => {
    setup()
    await screen.findByRole("button", { name: "Source" })
    await userEvent.click(screen.getByRole("button", { name: "Source" }))

    expect(await screen.findByTestId("report-editor")).toHaveTextContent("editor:source")
    await waitFor(() => expect(entryOf("r1")?.state.mode).toBe("source"))
  })

  it("lands on source when the tab arrives with mode set", async () => {
    setup({ state: { mode: "source" } })
    expect(await screen.findByTestId("report-editor")).toHaveTextContent("editor:source")
  })

  it("keeps the contents rail beside the editor in live and source", async () => {
    setup()
    expect(await screen.findByRole("navigation", { name: "Report contents" })).toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "Source" }))
    expect(await screen.findByRole("navigation", { name: "Report contents" })).toBeInTheDocument()
  })

  it("cancels the rename dialog without saving the new name", async () => {
    setup()
    await userEvent.click(await screen.findByRole("button", { name: "Report actions" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Rename" }))
    expect(await screen.findByRole("dialog", { name: "Rename report" })).toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "Cancel" }))
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Rename report" })).not.toBeInTheDocument(),
    )
    expect(http.requests.some((r) => r.method === "PUT")).toBe(false)
  })
})
