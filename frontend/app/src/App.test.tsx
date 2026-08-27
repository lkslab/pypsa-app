/**
 * The route table is the app's public address space. The redirects, the root,
 * the pre-project /workspace links and the bare admin path, are contracts with
 * old bookmarks, so they are pinned here.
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
import "@/features/networks/NetworkPage"
import "@/features/projects/ProjectsListPage"
import "@/features/workspace/WorkspaceShell"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
  Toaster: () => null,
}))

// The map is WebGL, which jsdom has no answer for.
vi.mock("@/features/map/MapView", () => ({
  default: ({ networkId }: { networkId: string }) => <div data-testid="map-view">{networkId}</div>,
}))

// The list pages scroll inside a Base UI scroll area, which asks its viewport
// for running animations on a timer that outlives the test. jsdom has no Web
// Animations, and the throw would surface as an unhandled error.
Element.prototype.getAnimations ??= () => []

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

function LocationProbe() {
  const { pathname, search } = useLocation()
  return <div data-testid="location">{pathname + search}</div>
}

const setup = (path: string) => {
  http.route("/api/v1/version/", { version: "1.0.0", mode: "server", auth_enabled: true, demo_mode: false, runs_enabled: false })
  http.route("/api/v1/auth/me", { username: "alice", role: "user", permissions: [] })
  http.route("/api/v1/networks/", { data: [], meta: { total: 0, owners: [] } })
  http.route("/api/v1/reports/", [])
  http.route("/api/v1/networks/n1", { id: "n1", name: "", filename: "n1.nc" })
  http.route("/api/v1/projects/", { data: [], meta: { total: 0, owners: [] } })
  http.route("/api/v1/projects/p1/contents", { networks: [], reports: [], runs: [] })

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
  it("sends the root to the projects list", async () => {
    setup("/")
    await waitFor(() => expect(location()).toBe("/projects"), { timeout: 5000 })
  })

  it("opens a network link on the standalone page, without redirecting away", async () => {
    setup("/networks/n1?view=map")
    expect(await screen.findByTestId("map-view", undefined, { timeout: 5000 })).toHaveTextContent("n1")
    expect(location()).toBe("/networks/n1?view=map")
  })

  it("mounts the workspace under a project", async () => {
    setup("/projects/p1")
    expect(await screen.findByText(/no editor open/i, undefined, { timeout: 5000 })).toBeInTheDocument()
    expect(location()).toBe("/projects/p1")
  })

  it("sends the bare workspace path to the projects list", async () => {
    setup("/workspace")
    await waitFor(() => expect(location()).toBe("/projects"), { timeout: 5000 })
  })

  it("sends a legacy workspace network link to the standalone page, params intact", async () => {
    setup("/workspace/networks/abc?view=tables")
    await waitFor(() => expect(location()).toBe("/networks/abc?view=tables"), { timeout: 5000 })
  })

  it("sends a legacy workspace report link to the projects list, its page being gone", async () => {
    setup("/workspace/reports/xyz")
    await waitFor(() => expect(location()).toBe("/projects"), { timeout: 5000 })
  })

  it("says so on the withdrawn reports page", async () => {
    setup("/reports")
    expect(await screen.findByText(/page not found/i)).toBeInTheDocument()
  })

  it("says so on the withdrawn assistant page", async () => {
    setup("/assistant")
    expect(await screen.findByText(/page not found/i)).toBeInTheDocument()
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
