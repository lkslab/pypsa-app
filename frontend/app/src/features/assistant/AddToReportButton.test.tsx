/**
 * `AddToReportButton` target resolution (focused report tab, else the session's
 * bound report, else nothing) and the append request it makes.
 */
import { render, screen, waitFor } from "@testing-library/react"
import { QueryClientProvider } from "@tanstack/react-query"
import userEvent from "@testing-library/user-event"
import { MemoryRouter } from "react-router"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { ReportResponse } from "@/lib/api/client"
import { useTabStore } from "@/workspace"
import { stubFetch, testQueryClient } from "@/test/query-harness"
import { AddToReportButton } from "./AddToReportButton"
import { SessionReportContext } from "./session-report"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))
const { toast } = await import("sonner")

afterEach(() => {
  vi.clearAllMocks()
  useTabStore.setState({ projects: {}, activeProjectId: null })
})

const DIRECTIVE = '::chart{source="statistics" form="bar"}'

const reportResponse = (id: string): ReportResponse => ({
  id,
  name: "Overview",
  markdown: DIRECTIVE,
  created_at: "2026-08-04T10:00:00",
  updated_at: "2026-08-04T10:00:00",
  project_id: "p1",
  effective_role: "owner",
})

function focusReportTab(reportId: string) {
  const entry = {
    key: `report:${reportId}`,
    desc: { kind: "report" as const, reportId, projectId: "p1" },
    state: { fields: {}, scratch: {} },
  }
  useTabStore.setState({
    activeProjectId: "p1",
    projects: { p1: { groups: [{ id: "g1", entries: [entry], activeKey: entry.key }], focusedGroupId: "g1" } },
  })
}

function mount(sessionReportId: string | null = null) {
  const http = stubFetch()
  http.route("/api/v1/reports/r1/append", reportResponse("r1"))
  http.route("/api/v1/reports/r2/append", reportResponse("r2"))
  render(
    <QueryClientProvider client={testQueryClient()}>
      <MemoryRouter>
        <SessionReportContext.Provider value={sessionReportId}>
          <AddToReportButton directive={DIRECTIVE} />
        </SessionReportContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  )
  return http
}

const appends = (http: ReturnType<typeof stubFetch>) =>
  http.requests.filter((r) => r.path.endsWith("/append"))

describe("AddToReportButton", () => {
  it("renders nothing with no report tab and no bound session report", () => {
    mount()
    expect(screen.queryByRole("button", { name: "Add to report" })).not.toBeInTheDocument()
  })

  it("posts the directive to the focused report tab's report", async () => {
    focusReportTab("r1")
    const http = mount("r2")
    await userEvent.setup().click(screen.getByRole("button", { name: "Add to report" }))

    await waitFor(() => expect(appends(http)).toHaveLength(1))
    expect(appends(http)[0]).toMatchObject({ method: "POST", path: "/api/v1/reports/r1/append", body: { markdown: DIRECTIVE } })
  })

  it("falls back to the session's bound report", async () => {
    const http = mount("r2")
    await userEvent.setup().click(screen.getByRole("button", { name: "Add to report" }))

    await waitFor(() => expect(appends(http)).toHaveLength(1))
    expect(appends(http)[0].path).toBe("/api/v1/reports/r2/append")
  })

  it("offers Open on the success toast", async () => {
    const http = mount("r2")
    await userEvent.setup().click(screen.getByRole("button", { name: "Add to report" }))

    await waitFor(() => expect(toast.success).toHaveBeenCalled())
    expect(appends(http)).toHaveLength(1)
    expect(toast.success).toHaveBeenCalledWith(
      "Added to report",
      expect.objectContaining({ action: expect.objectContaining({ label: "Open" }) }),
    )
  })
})
