/**
 * The route table is the app's public address space. The redirects — the root,
 * legacy network links, the bare admin path — are contracts with old bookmarks,
 * so they are pinned here.
 */
import { render, screen, waitFor } from "@testing-library/react"
import { useLocation } from "react-router"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { AuthProvider } from "@/stores/auth"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { AppRoutes } from "./App"
// Warm the lazy page chunks: a redirect only commits once its target chunk has
// loaded, and vitest's on-demand transform would blow the waitFor budget.
import "@/features/networks/NetworksListPage"
import "@/features/workspace/WorkspaceShell"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
  Toaster: () => null,
}))

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

function LocationProbe() {
  const { pathname, search } = useLocation()
  return <div data-testid="location">{pathname + search}</div>
}

const setup = (path: string) => {
  http.route("/api/v1/version/", { version: "1.0.0", demo_mode: false, runs_enabled: false })
  http.route("/api/v1/auth/me", { username: "alice", role: "user", permissions: [] })
  http.route("/api/v1/networks/", { data: [], meta: { total: 0, owners: [] } })
  http.route("/api/v1/reports/", [])

  const Wrapper = wrapper(testQueryClient(), [path])
  render(
    <Wrapper>
      <AuthProvider>
        <AppRoutes />
        <LocationProbe />
      </AuthProvider>
    </Wrapper>,
  )
}

const location = () => screen.getByTestId("location").textContent

describe("AppRoutes", () => {
  it("sends the root to the networks list", async () => {
    setup("/")
    await waitFor(() => expect(location()).toBe("/networks"), { timeout: 5000 })
  })

  it("carries a legacy network link into the workspace, params intact", async () => {
    setup("/networks/n1?view=tables")
    await waitFor(() => expect(location()).toBe("/workspace/networks/n1?view=tables"), { timeout: 5000 })
  })

  it("sends the bare admin path to its first resource", async () => {
    setup("/admin")
    await waitFor(() => expect(location()).toBe("/admin/users"), { timeout: 5000 })
  })

  it("says so on a path nothing matches, keeping the URL", async () => {
    setup("/nonsense")
    expect(await screen.findByText(/page not found/i)).toBeInTheDocument()
    expect(location()).toBe("/nonsense")
  })
})
