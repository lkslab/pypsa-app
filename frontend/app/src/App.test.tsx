/**
 * The route table is the app's public address space. The redirects, the root
 * and the bare admin path are contracts with bookmarks, so they are pinned here.
 */
import { render, screen, waitFor } from "@testing-library/react"
import { useLocation } from "react-router"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { AuthProvider } from "@/stores/auth-provider"
import {
  EMPTY_CONTENTS,
  EMPTY_MAP_GEO,
  LIST_META,
  ME,
  stubFetch,
  testQueryClient,
  VERSION,
  wrapper,
  type FetchStub,
} from "@/test/query-harness"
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

// The list pages scroll inside a Base UI scroll area, which asks its viewport
// for running animations on a timer that outlives the test. jsdom has no Web
// Animations, and the throw would surface as an unhandled error.
Element.prototype.getAnimations ??= () => []

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  document.title = "PyPSA App"
})

function LocationProbe() {
  const { pathname, search } = useLocation()
  return <div data-testid="location">{pathname + search}</div>
}

const setup = (path: string) => {
  http.route("/api/v1/version/", VERSION)
  http.route("/api/v1/auth/me", ME)
  http.route("/api/v1/networks/", { data: [], meta: { ...LIST_META, owners: [] } })
  http.route("/api/v1/reports/", [])
  // The page reads the owner to decide what it may offer, so a network without
  // one crashes the render before any assertion gets a chance.
  http.route("/api/v1/networks/n1", {
    id: "n1",
    name: "",
    filename: "n1.nc",
    created_at: "2026-01-01T00:00:00Z",
    visibility: "private",
    effective_visibility: "private",
    record_missing: false,
    owner: { id: "u1", username: "alice" },
  })
  http.route("/api/v1/networks/n1/components/Carrier", {
    columns: [],
    component: "Carrier",
    data: [],
    dtypes: {},
    index: [],
    limit: 50,
    offset: 0,
    total: 0,
  })
  http.route("/api/v1/networks/n1/map", EMPTY_MAP_GEO)
  http.route("/api/v1/projects/", { data: [], meta: LIST_META })
  http.route("/api/v1/projects/p1/contents", EMPTY_CONTENTS)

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
    setup("/networks/n1?view=tables")
    expect(await screen.findByText(/no components/i, undefined, { timeout: 5000 })).toBeInTheDocument()
    expect(location()).toBe("/networks/n1?view=tables")
  })

  it("renders the map lens for ?view=map instead of crashing", async () => {
    setup("/networks/n1?view=map")
    expect(
      await screen.findByRole("button", { name: "Select carrier" }, { timeout: 5000 }),
    ).toBeInTheDocument()
  })

  it("mounts the workspace under a project, chat filling the empty editor", async () => {
    setup("/projects/p1")
    expect(
      await screen.findByText(/assistant is not configured/i, undefined, { timeout: 5000 }),
    ).toBeInTheDocument()
    expect(location()).toBe("/projects/p1")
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

  it("titles the tab from the section a page sits in", async () => {
    setup("/networks")
    await waitFor(() => expect(document.title).toBe("Networks · PyPSA App"), { timeout: 5000 })
  })

  it("lets a network name the tab once it has loaded", async () => {
    setup("/networks/n1")
    await waitFor(() => expect(document.title).toBe("n1.nc · PyPSA App"), { timeout: 5000 })
  })

  it("titles a path nothing matches", async () => {
    setup("/nonsense")
    await waitFor(() => expect(document.title).toBe("Not found · PyPSA App"))
  })
})
