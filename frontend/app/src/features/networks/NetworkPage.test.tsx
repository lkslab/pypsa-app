/**
 * The standalone network page carries the state the workspace kept in its tab
 * store, so what is pinned here is the round trip through the URL. It wears the
 * shared IdentityBar, and the selected component and the selected row live in
 * the query string. What the tables write back, and what a network that is
 * gone renders instead.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes, useLocation, useNavigate } from "react-router"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { AuthProvider } from "@/stores/auth-provider"
import { EMPTY_MAP_GEO, LIST_META, ME, VERSION, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import NetworkPage from "./NetworkPage"
// Warm the lazy chunks. On a loaded run vitest's on-demand transform of a lens
// view alone can outlast the findBy budget; the map chunk (maplibre + deck.gl)
// is the heaviest, and it is the default lens.
import "@/features/tables/TablesView"
import "@/features/map/MapView"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const NETWORK_ID = "11111111-1111-1111-1111-111111111111"

const emptyTable = (component: string) => ({ columns: [], index: [], data: [], dtypes: {}, component, limit: 50, offset: 0, total: 0 })

const busTable = {
  columns: ["v_nom"],
  index: ["bus-a"],
  data: [[380]],
  dtypes: { v_nom: "float64" },
  component: "Bus",
  limit: 50,
  offset: 0,
  total: 1,
}

// The component select waits on its popup's animations, which jsdom has no Web
// Animations API to report. Scoped to this file, because other suites depend on
// the absence of the API to keep their animated parts unmounted.
Element.prototype.getAnimations ??= () => []

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

/** The URL, plus the only way back through the memory router's history. */
function LocationProbe() {
  const { pathname, search } = useLocation()
  const navigate = useNavigate()
  return (
    <>
      <div data-testid="location">{pathname + search}</div>
      <button onClick={() => navigate(-1)}>go back</button>
    </>
  )
}

const location = () => screen.getByTestId("location").textContent
const goBack = () => userEvent.click(screen.getByRole("button", { name: "go back" }))

const PROJECT_ID = "22222222-2222-2222-2222-222222222222"

const project = {
  id: PROJECT_ID,
  user_id: "u1",
  name: "Nordics",
  description: null,
  visibility: "private" as const,
  path_missing: false,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
}

const setup = ({
  search = "",
  status = 200,
  owner = "alice",
  role = "user",
  permissions = [] as string[],
  mode = "server" as "server" | "local",
  projectId = null as string | null,
} = {}) => {
  http.route("/api/v1/version/", { ...VERSION, mode })
  http.route("/api/v1/auth/me", { ...ME, role, permissions })
  http.route("/api/v1/projects/", {
    data: projectId ? [project] : [],
    meta: { ...LIST_META, total: projectId ? 1 : 0, count: projectId ? 1 : 0 },
  })
  http.route(
    `/api/v1/networks/${NETWORK_ID}`,
    status === 200
      ? {
          id: NETWORK_ID,
          name: "Base",
          filename: "base.nc",
          visibility: "private",
          effective_visibility: "private",
          owner: { username: owner },
          project_id: projectId,
          components_count: { Bus: 3, Line: 2 },
        }
      : { detail: "Network not found" },
    status,
  )
  http.route(`/api/v1/networks/${NETWORK_ID}/components/Carrier`, emptyTable("Carrier"))
  http.route(`/api/v1/networks/${NETWORK_ID}/components/Bus`, busTable)
  http.route(`/api/v1/networks/${NETWORK_ID}/components/Line`, emptyTable("Line"))
  http.route(`/api/v1/networks/${NETWORK_ID}/map`, EMPTY_MAP_GEO)

  const Wrapper = wrapper(testQueryClient(), [`/networks/${NETWORK_ID}${search}`])
  render(
    <Wrapper>
      <AuthProvider>
        <Routes>
          <Route path="/networks" element={<div>networks list</div>} />
          <Route path="/networks/:networkId" element={<NetworkPage />} />
        </Routes>
        <LocationProbe />
      </AuthProvider>
    </Wrapper>,
  )
}

describe("NetworkPage", () => {
  it("renders the network name in the identity bar", async () => {
    setup()
    expect(await screen.findByText("Base")).toBeInTheDocument()
  })

  it("shows the Map/Tables switcher, defaulting to the map lens", async () => {
    setup()
    expect(await screen.findByRole("button", { name: "Map" })).toHaveAttribute("data-pressed")
    expect(screen.getByRole("button", { name: "Tables" })).not.toHaveAttribute("data-pressed")
    expect(await screen.findByRole("button", { name: "Select carrier" })).toBeInTheDocument()
    expect(screen.queryByText(/\d+ rows/)).not.toBeInTheDocument()
  })

  it("renders the map lens for ?view=map without crashing", async () => {
    setup({ search: "?view=map" })
    await screen.findByText("Base")
    expect(await screen.findByRole("button", { name: "Select carrier" })).toBeInTheDocument()
  })

  it("shows the tables of the component the route names", async () => {
    setup({ search: "?view=tables&component=Bus" })
    expect(await screen.findByText("bus-a")).toBeInTheDocument()
  })

  it("writes a table row click into the URL", async () => {
    setup({ search: "?view=tables&component=Bus" })
    await userEvent.click(await screen.findByText("bus-a"))
    await waitFor(() => expect(location()).toContain("row=bus-a"))
    expect(location()).toContain("component=Bus")
  })

  it("summons no detail column when a row is selected", async () => {
    setup({ search: "?view=tables&component=Bus&row=bus-a" })
    await screen.findByText("bus-a")
    expect(screen.queryByRole("button", { name: /close selection/i })).not.toBeInTheDocument()
  })

  it("replaces rather than stacks history when selecting a row", async () => {
    setup({ search: "?view=tables&component=Bus" })
    await userEvent.click(await screen.findByText("bus-a"))
    await waitFor(() => expect(location()).toContain("row=bus-a"))

    // The click replaced the entry it came from, so there is nothing behind it.
    await goBack()
    expect(location()).toContain("row=bus-a")
  })

  it("offers the assign menu to the owner", async () => {
    setup()
    expect(await screen.findByRole("button", { name: /move to project/i })).toBeInTheDocument()
  })

  it("hides the assign menu from an admin who does not own the network", async () => {
    // The attach route keeps the project to the owner, so an admin's click here
    // would only ever come back 404.
    setup({
      owner: "bob",
      role: "admin",
      permissions: ["networks:manage_all", "runs:manage_all", "users:manage"],
    })

    await screen.findByText("Base")
    expect(screen.queryByRole("button", { name: /move to project/i })).not.toBeInTheDocument()
  })

  it("names the project's reach beside the title on a server", async () => {
    setup({ projectId: PROJECT_ID })
    expect(await screen.findByText(/private via nordics/i)).toBeInTheDocument()
  })

  it("names no reach in local mode, which has no visibility concept", async () => {
    setup({ projectId: PROJECT_ID, mode: "local" })
    // The assign menu naming the project proves both lookups have landed.
    await screen.findByText("Base")
    await screen.findByRole("button", { name: /project: nordics/i })
    expect(screen.queryByText(/private via/i)).not.toBeInTheDocument()
  })

  it("sends sort_by=name, not the UI's internal 'index' key, when sorting by name", async () => {
    setup({ search: "?view=tables&component=Bus" })
    await screen.findByText("bus-a")
    await userEvent.click(screen.getByRole("button", { name: "name" }))

    await waitFor(() => {
      const req = http.requests
        .filter((r) => r.path === `/api/v1/networks/${NETWORK_ID}/components/Bus`)
        .at(-1)!
      expect(new URL(req.url).searchParams.get("sort_by")).toBe("name")
    })
  })

  it("links the download action to the export endpoint", async () => {
    setup()
    await screen.findByText("Base")
    expect(screen.getByRole("link", { name: /download \.nc/i })).toHaveAttribute(
      "href",
      `/api/v1/networks/${NETWORK_ID}/export`,
    )
  })

  it("says so when the network is gone rather than spinning forever", async () => {
    setup({ status: 404 })
    expect(await screen.findByText(/could not load/i)).toBeInTheDocument()
    expect(screen.getByRole("link", { name: /back to networks/i })).toBeInTheDocument()
  })

  it("retries the network query from the failed state", async () => {
    setup({ status: 500 })
    const retry = await screen.findByRole("button", { name: /try again/i })
    const before = http.requests.filter((r) => r.path === `/api/v1/networks/${NETWORK_ID}`).length

    await userEvent.click(retry)

    await waitFor(() => {
      const after = http.requests.filter((r) => r.path === `/api/v1/networks/${NETWORK_ID}`).length
      expect(after).toBeGreaterThan(before)
    })
  })
})
