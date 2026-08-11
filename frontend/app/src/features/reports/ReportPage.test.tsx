/**
 * The report page decides what its tab is looking at and who may change it. The
 * branches that matter — a report about no networks, one owned by someone else,
 * one that is gone — are invisible to tsc, so they are rendered here.
 */
import type { ReactNode } from "react"
import { render, screen } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { AuthProvider } from "@/stores/auth"
import { TabProvider } from "@/stores/tab-context"
import { openTab, useTabStore, type TabEntry } from "@/stores/tabs"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import ReportPage from "./ReportPage"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const REPORT_ID = "22222222-2222-2222-2222-222222222222"
const NETWORK_ID = "33333333-3333-3333-3333-333333333333"

const report = (overrides: Record<string, unknown> = {}) => ({
  id: REPORT_ID,
  name: "Overview",
  owner: { id: "u1", username: "alice" },
  network_ids: [],
  content: { version: 2, sections: [] },
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  ...overrides,
})

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  useTabStore.persist?.clearStorage?.()
  useTabStore.setState(useTabStore.getInitialState())
  openTab({ kind: "report", reportId: REPORT_ID })
})

/** Mirrors EditorGroup: the page reads its report id from the tab it renders in. */
function InTab({ children }: { children: ReactNode }) {
  const group = useTabStore((s) => s.groups[0]!)
  const entry = group.entries.find((e) => e.key === group.activeKey) as TabEntry
  return (
    <TabProvider groupId={group.id} entry={entry} isFocused>
      {children}
    </TabProvider>
  )
}

const setup = ({ username = "alice", status = 200, overrides = {} } = {}) => {
  http.route("/api/v1/version/", { version: "1.0.0", demo_mode: false, runs_enabled: false })
  http.route("/api/v1/auth/me", { username, role: "user", permissions: [] })
  http.route(
    `/api/v1/reports/${REPORT_ID}`,
    status === 200 ? report(overrides) : { detail: "Report not found" },
    status,
  )
  http.route(`/api/v1/networks/${NETWORK_ID}`, { id: NETWORK_ID, name: "Base", filename: "base.nc" })

  const Wrapper = wrapper(testQueryClient())
  render(
    <Wrapper>
      <AuthProvider>
        <InTab>
          <ReportPage />
        </InTab>
      </AuthProvider>
    </Wrapper>,
  )
}

describe("ReportPage", () => {
  it("shows the report its tab points at", async () => {
    setup()
    expect(await screen.findByText("Overview")).toBeInTheDocument()
  })

  it("offers the owner a way to attach networks when it has none", async () => {
    setup()
    expect(await screen.findByRole("button", { name: /attach networks/i })).toBeInTheDocument()
  })

  it("names each attached network, detachable by the owner", async () => {
    setup({ overrides: { network_ids: [NETWORK_ID] } })
    expect(await screen.findByText("Base")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /detach network/i })).toBeInTheDocument()
  })

  it("gives someone else's report no editing affordances", async () => {
    setup({ username: "bob", overrides: { network_ids: [NETWORK_ID] } })
    // Read mode, so the name is both the toolbar label and the document heading.
    await screen.findAllByText("Overview")
    expect(screen.queryByRole("button", { name: /detach network/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /attach networks/i })).not.toBeInTheDocument()
  })

  it("says so when the report is gone rather than spinning forever", async () => {
    setup({ status: 404 })
    expect(await screen.findByText(/unavailable/i)).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /close tab/i })).toBeInTheDocument()
  })
})
