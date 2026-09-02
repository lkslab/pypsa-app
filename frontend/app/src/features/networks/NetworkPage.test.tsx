/**
 * The standalone network page carries the state the workspace kept in its tab
 * store, so what is pinned here is the round trip through the URL. It wears the
 * shared IdentityBar with a Map/Tables LensToggle, and the lens, the selected
 * component and the selected row all live in the query string. Which view the
 * route asks for, what the toolbar and the tables write back, and what a network
 * that is gone renders instead.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes, useLocation, useNavigate } from "react-router"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { AuthProvider } from "@/stores/auth"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { asWorkspaceView } from "@/stores/tabs"
import NetworkPage from "./NetworkPage"
// Warm the lazy chunks. On a loaded run vitest's on-demand transform of the
// tables view alone can outlast the findBy budget.
import "@/features/tables/TablesView"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

// The map is WebGL, which jsdom has no answer for. The page's contract with it
// is the network it hands over, so a stub says everything the page decides.
vi.mock("@/features/map/MapView", () => ({
  default: ({ networkId }: { networkId: string }) => <div data-testid="map-view">{networkId}</div>,
}))

const NETWORK_ID = "11111111-1111-1111-1111-111111111111"

const emptyTable = { columns: [], index: [], data: [], dtypes: {}, total: 0 }

const busTable = {
  columns: ["v_nom"],
  index: ["bus-a"],
  data: [[380]],
  dtypes: { v_nom: "float64" },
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
  visibility: "private",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
}

const setup = ({
  search = "",
  status = 200,
  owner = "alice",
  role = "user",
  permissions = [] as string[],
  mode = "server",
  projectId = null as string | null,
} = {}) => {
  http.route("/api/v1/version/", { version: "1.0.0", mode, auth_enabled: true, runs_enabled: false })
  http.route("/api/v1/auth/me", { username: "alice", role, permissions })
  http.route("/api/v1/projects/", {
    data: projectId ? [project] : [],
    meta: { total: projectId ? 1 : 0, owners: [] },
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
  http.route(`/api/v1/networks/${NETWORK_ID}/components/Carrier`, emptyTable)
  http.route(`/api/v1/networks/${NETWORK_ID}/components/Bus`, busTable)
  http.route(`/api/v1/networks/${NETWORK_ID}/components/Line`, emptyTable)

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

  it("renders the Map and Tables lens buttons", async () => {
    setup()
    expect(await screen.findByRole("button", { name: "Map" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Tables" })).toBeInTheDocument()
  })

  it("opens on the map when the route asks for no view", async () => {
    setup()
    expect(await screen.findByTestId("map-view")).toHaveTextContent(NETWORK_ID)
  })

  it("switches to the tables view and writes it to the URL on click", async () => {
    setup()
    await screen.findByTestId("map-view")
    await userEvent.click(screen.getByRole("button", { name: "Tables" }))
    expect(await screen.findByText(/\d+ rows/)).toBeInTheDocument()
    await waitFor(() => expect(location()).toContain("view=tables"))
    expect(screen.queryByTestId("map-view")).not.toBeInTheDocument()
  })

  it("lands on the tables view from ?view=tables", async () => {
    setup({ search: "?view=tables" })
    expect(await screen.findByText(/\d+ rows/)).toBeInTheDocument()
    expect(screen.queryByTestId("map-view")).not.toBeInTheDocument()
  })

  it("shows the tables of the component the route names", async () => {
    setup({ search: "?view=tables&component=Bus" })
    expect(await screen.findByText("bus-a")).toBeInTheDocument()
    expect(screen.queryByTestId("map-view")).not.toBeInTheDocument()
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

  it("makes leaving the map a history entry, so back returns to it", async () => {
    setup()
    await screen.findByTestId("map-view")
    await userEvent.click(screen.getByRole("button", { name: "Tables" }))
    await waitFor(() => expect(location()).toContain("view=tables"))

    await goBack()
    await waitFor(() => expect(location()).not.toContain("view=tables"))
  })

  it("refines rather than stacks history while the view stays put", async () => {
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

    await screen.findByTestId("map-view")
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

  it("says so when the network is gone rather than spinning forever", async () => {
    setup({ status: 404 })
    expect(await screen.findByText(/unavailable/i)).toBeInTheDocument()
    expect(screen.getByRole("link", { name: /back to networks/i })).toBeInTheDocument()
  })
})

describe("asWorkspaceView", () => {
  it("narrows a stale value to map and keeps tables", () => {
    expect(asWorkspaceView("foo")).toBe("map")
    expect(asWorkspaceView("tables")).toBe("tables")
  })
})
