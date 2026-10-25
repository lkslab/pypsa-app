/**
 * The planned run's tab (lkslab/pypsa-app#496): its Inputs board while the
 * study plans, a pointer to the run once it is submitted, and a way out when
 * the study has no run in planning.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { AuthProvider } from "@/stores/auth-provider"
import { TabProvider } from "@/stores/tab-providers"
import { activeEntry, groupsOf, useTabStore } from "@/stores/tabs"
import { LIST_META, ME, RUN, VERSION, stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import PlannedRunPage from "./PlannedRunPage"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const PROJECT_ID = "p1"
const SESSION_ID = "s1"
const KEY = `planned:${SESSION_ID}`
const PLANNED = {
  session_id: SESSION_ID,
  name: "Planned run",
  stage: "scoping" as const,
  countries: ["ES", "PT"],
  created_at: "2026-10-23T10:00:00Z",
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  http.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
  http.route("/api/v1/auth/me", ME)
  http.route(`/api/v1/projects/${PROJECT_ID}/board`, [])
  http.route(`/api/v1/projects/${PROJECT_ID}/ledger`, [])
  http.route("/api/v1/runs/", { data: [], meta: LIST_META })
})

function Host() {
  const group = useTabStore((s) => groupsOf(s)[0])
  const entry = group && activeEntry(group)
  if (!entry) return null
  return (
    <TabProvider groupId={group.id} entry={entry} isFocused>
      <PlannedRunPage />
    </TabProvider>
  )
}

function renderPage() {
  useTabStore.setState({
    projects: {
      [PROJECT_ID]: {
        groups: [{ id: "g1", entries: [{ key: KEY, desc: { kind: "planned", sessionId: SESSION_ID }, state: {} }], activeKey: KEY }],
        focusedGroupId: "g1",
      },
    },
    activeProjectId: PROJECT_ID,
  })
  render(
    <MemoryRouter initialEntries={[`/projects/${PROJECT_ID}/planned/${SESSION_ID}`]}>
      <QueryClientProvider client={testQueryClient()}>
        <AuthProvider>
          <Host />
        </AuthProvider>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe("PlannedRunPage", () => {
  it("shows the study's Inputs board with what its maps frame", async () => {
    http.route(`/api/v1/projects/${PROJECT_ID}/planned-run`, PLANNED)
    renderPage()
    expect(await screen.findByText("Scoping · maps framed on ES, PT")).toBeInTheDocument()
    expect(await screen.findByText("No inputs to show")).toBeInTheDocument()
    const request = http.requests.find((r) => r.path === `/api/v1/projects/${PROJECT_ID}/board`)
    expect(new URL(request!.url).searchParams.get("kind")).toBe("planned")
    expect(screen.queryByRole("tab")).not.toBeInTheDocument()
  })

  it("points to the run once the study submitted it", async () => {
    http.route(`/api/v1/projects/${PROJECT_ID}/planned-run`, null)
    http.route("/api/v1/runs/", { data: [{ ...RUN, id: "r9", agent_session_id: SESSION_ID }], meta: LIST_META })
    renderPage()
    await userEvent.click(await screen.findByRole("button", { name: "Open run" }))
    const entries = groupsOf(useTabStore.getState()).flatMap((g) => g.entries)
    expect(entries.map((e) => e.key)).toEqual(["run:r9"])
    expect(entries[0].state.section).toBe("inputs")
  })

  it("offers to close a tab whose study plans no run", async () => {
    http.route(`/api/v1/projects/${PROJECT_ID}/planned-run`, null)
    renderPage()
    expect(await screen.findByText("No planned run")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: "Close tab" }))
    expect(groupsOf(useTabStore.getState()).flatMap((g) => g.entries)).toEqual([])
  })
})
