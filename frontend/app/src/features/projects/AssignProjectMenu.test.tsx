/**
 * Projects reach the global lists through two things: a filter the backend
 * understands, and one control that files a row under a project. What is pinned
 * here is the wire format of the filter, the name a filed row shows, and the
 * three ways the control can end. Attach, detach, and the one attach that hands
 * a private object to a public project and has to say so first.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes, useLocation } from "react-router"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { AppDialogs } from "@/components/shell/AppDialogs"
import { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } from "@/components/ui/dropdown-menu"
import { AuthProvider } from "@/stores/auth-provider"
import { useDialogStore } from "@/stores/dialogs"
import { LIST_META, VERSION, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import NetworksListPage from "@/features/networks/NetworksListPage"
import { AssignProjectItems, AssignProjectMenu } from "./AssignProjectMenu"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const ALPHA = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
const BETA = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
const GAMMA = "cccccccc-cccc-cccc-cccc-cccccccccccc"
const FOREIGN = "dddddddd-dddd-dddd-dddd-dddddddddddd"
const NETWORK_ID = "11111111-1111-1111-1111-111111111111"

const ME = "u1"

const project = (id: string, name: string, visibility: "public" | "private", user_id = ME) => ({
  id,
  user_id,
  name,
  description: null,
  visibility,
  path_missing: false,
  created_at: "2025-01-01T00:00:00Z",
  updated_at: "2025-01-01T00:00:00Z",
})

// The list endpoint answers with other people's public projects too, which the
// caller can read but cannot attach anything to.
const PROJECTS = {
  data: [
    project(ALPHA, "Alpha", "private"),
    project(BETA, "Beta", "public"),
    project(GAMMA, "Gamma", "public"),
    project(FOREIGN, "Foreign", "public", "u2"),
  ],
  meta: { ...LIST_META, total: 4, count: 4 },
}

let http: FetchStub

beforeEach(() => {
  vi.clearAllMocks()
  http = stubFetch()
  localStorage.clear()
  useDialogStore.setState({ open: null })
  http.route("/api/v1/version/", VERSION)
  http.route("/api/v1/auth/me", { id: ME, username: "alice", role: "user", permissions: [], created_at: "2025-01-01T00:00:00Z" })
  http.route("/api/v1/projects/", PROJECTS)
})

function LocationProbe() {
  const { pathname } = useLocation()
  return <div data-testid="location">{pathname}</div>
}

const renderUi = (ui: React.ReactNode, path = "/") => {
  const Wrapper = wrapper(testQueryClient(), [path])
  render(
    <Wrapper>
      <AuthProvider>
        {ui}
        <AppDialogs />
        <LocationProbe />
      </AuthProvider>
    </Wrapper>,
  )
}

const lastNetworksQuery = () =>
  new URL(
    http.requests.filter((r) => r.path === "/api/v1/networks/").at(-1)!.url,
  ).searchParams.get("filter_q")

const networkRow = (projectId: string | null) => ({
  id: NETWORK_ID,
  name: "Base",
  filename: "base.nc",
  visibility: "private" as const,
  effective_visibility: "private" as const,
  record_size: 1024,
  record_missing: false,
  components_count: { Bus: 3 },
  owner: { id: ME, username: "alice" },
  project_id: projectId,
  created_at: "2025-01-01T00:00:00Z",
})

describe("the project facet and column on a global list", () => {
  it("sends the project facet as an `in` filter the backend understands", async () => {
    http.route("/api/v1/networks/", { data: [networkRow(null)], meta: { ...LIST_META, total: 1, count: 1 } })
    renderUi(<NetworksListPage />, "/networks")

    await screen.findByText("base.nc")
    await userEvent.click(await screen.findByRole("button", { name: "Project" }))
    await userEvent.click(await screen.findByRole("menuitemcheckbox", { name: "Alpha" }))

    await waitFor(() =>
      expect(JSON.parse(lastNetworksQuery()!)).toEqual({
        type: "in",
        field: "project",
        values: [ALPHA],
      }),
    )
  })

  it("offers unassigned as a facet value of its own", async () => {
    http.route("/api/v1/networks/", { data: [networkRow(null)], meta: { ...LIST_META, total: 1, count: 1 } })
    renderUi(<NetworksListPage />, "/networks")

    await screen.findByText("base.nc")
    await userEvent.click(await screen.findByRole("button", { name: "Project" }))
    await userEvent.click(await screen.findByRole("menuitemcheckbox", { name: /no project/i }))

    await waitFor(() =>
      expect(JSON.parse(lastNetworksQuery()!)).toEqual({
        type: "in",
        field: "project",
        values: ["none"],
      }),
    )
  })

  it("names the project a row is filed under rather than showing its id", async () => {
    http.route("/api/v1/networks/", { data: [networkRow(ALPHA)], meta: { ...LIST_META, total: 1, count: 1 } })
    renderUi(<NetworksListPage />, "/networks")

    expect(await screen.findByRole("cell", { name: "Alpha" })).toBeInTheDocument()
  })
})

describe("AssignProjectMenu", () => {
  it("attaches by patching the project id onto the object", async () => {
    renderUi(<AssignProjectMenu kind="network" objectId={NETWORK_ID} projectId={null} />)

    await userEvent.click(await screen.findByRole("button", { name: /move to project/i }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Alpha" }))

    await waitFor(() => expect(http.last()?.method).toBe("PATCH"))
    expect(http.last()).toMatchObject({
      path: `/api/v1/networks/${NETWORK_ID}`,
      body: { project_id: ALPHA },
    })
  })

  it("detaches by patching a null project id", async () => {
    renderUi(<AssignProjectMenu kind="network" objectId={NETWORK_ID} projectId={ALPHA} />)

    await userEvent.click(await screen.findByRole("button", { name: /project: alpha/i }))
    await userEvent.click(await screen.findByRole("menuitem", { name: /no project/i }))

    await waitFor(() => expect(http.last()?.method).toBe("PATCH"))
    expect(http.last()).toMatchObject({
      path: `/api/v1/networks/${NETWORK_ID}`,
      body: { project_id: null },
    })
  })

  it("warns before a private object inherits a public project's reach", async () => {
    renderUi(
      <AssignProjectMenu
        kind="network"
        objectId={NETWORK_ID}
        projectId={null}
        effectiveVisibility="private"
      />,
    )

    await userEvent.click(await screen.findByRole("button", { name: /move to project/i }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Beta" }))

    expect(await screen.findByText(/becomes public via/i)).toBeInTheDocument()
    expect(http.requests.some((r) => r.method === "PATCH")).toBe(false)

    await userEvent.click(screen.getByRole("button", { name: /add to project/i }))
    await waitFor(() => expect(http.last()?.method).toBe("PATCH"))
    expect(http.last()).toMatchObject({ body: { project_id: BETA } })
    // The warning goes only once the move has landed.
    await waitFor(() => expect(screen.queryByText(/becomes public via/i)).not.toBeInTheDocument())
  })

  it("keeps the warning open when the confirmed move fails, so it can be retried", async () => {
    renderUi(
      <AssignProjectMenu
        kind="network"
        objectId={NETWORK_ID}
        projectId={null}
        effectiveVisibility="private"
      />,
    )

    await userEvent.click(await screen.findByRole("button", { name: /move to project/i }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Beta" }))
    await screen.findByText(/becomes public via/i)

    http.reply({ detail: "boom" }, 500)
    await userEvent.click(screen.getByRole("button", { name: /add to project/i }))

    await waitFor(() => expect(http.last()?.method).toBe("PATCH"))
    expect(await screen.findByText(/becomes public via/i)).toBeInTheDocument()
  })

  it("keeps the object where it is when the warning is dismissed", async () => {
    renderUi(
      <AssignProjectMenu
        kind="network"
        objectId={NETWORK_ID}
        projectId={null}
        effectiveVisibility="private"
      />,
    )

    await userEvent.click(await screen.findByRole("button", { name: /move to project/i }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Beta" }))
    await screen.findByText(/becomes public via/i)

    await userEvent.click(screen.getByRole("button", { name: "Keep private" }))
    expect(http.requests.some((r) => r.method === "PATCH")).toBe(false)
  })

  it("leaves out the projects the caller could only read, since attaching to one is refused", async () => {
    renderUi(<AssignProjectMenu kind="network" objectId={NETWORK_ID} projectId={null} />)

    await userEvent.click(await screen.findByRole("button", { name: /move to project/i }))
    expect(await screen.findByRole("menuitem", { name: "Alpha" })).toBeInTheDocument()
    expect(screen.queryByRole("menuitem", { name: "Foreign" })).not.toBeInTheDocument()
  })

  it("skips the warning when the object already reads public, without looking the project up", async () => {
    renderUi(
      <AssignProjectMenu
        kind="network"
        objectId={NETWORK_ID}
        projectId={BETA}
        effectiveVisibility="public"
      />,
    )

    await userEvent.click(await screen.findByRole("button", { name: /project: beta/i }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Gamma" }))

    await waitFor(() => expect(http.last()?.method).toBe("PATCH"))
    expect(http.last()).toMatchObject({ body: { project_id: GAMMA } })
  })

  it("opens an attached object in its project workspace", async () => {
    renderUi(
      <Routes>
        <Route path="/networks" element={<AssignProjectMenu kind="network" objectId={NETWORK_ID} projectId={ALPHA} />} />
        <Route path="/projects/:projectId/*" element={<div>workspace</div>} />
      </Routes>,
      "/networks",
    )

    await userEvent.click(await screen.findByRole("button", { name: /project: alpha/i }))
    await userEvent.click(await screen.findByRole("menuitem", { name: /open in project/i }))

    await waitFor(() =>
      expect(screen.getByTestId("location")).toHaveTextContent(
        `/projects/${ALPHA}/networks/${NETWORK_ID}`,
      ),
    )
  })
})

describe("AssignProjectItems", () => {
  const renderInParentMenu = (projectId: string | null) =>
    renderUi(
      <DropdownMenu defaultOpen>
        <DropdownMenuTrigger render={<button>Network actions</button>} />
        <DropdownMenuContent>
          <AssignProjectItems kind="network" objectId={NETWORK_ID} projectId={projectId} />
        </DropdownMenuContent>
      </DropdownMenu>,
    )

  it("lists the projects inside the parent menu and attaches on click", async () => {
    renderInParentMenu(null)

    await userEvent.click(await screen.findByRole("menuitem", { name: /move to project/i }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Alpha" }))

    await waitFor(() => expect(http.last()?.method).toBe("PATCH"))
    expect(http.last()).toMatchObject({
      path: `/api/v1/networks/${NETWORK_ID}`,
      body: { project_id: ALPHA },
    })
  })
})
