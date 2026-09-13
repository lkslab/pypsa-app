/**
 * The networks manager wears a different surface per deployment: a server
 * uploads files and shares them, local mode links files in place and has no
 * visibility concept at all. That split is what is pinned here.
 */
import { fireEvent, render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { AuthProvider } from "@/stores/auth-provider"
import { useDialogStore } from "@/stores/dialogs"
import { LIST_META, ME, VERSION, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import NetworksListPage from "./NetworksListPage"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const network = (effectiveRole: "owner" | "editor" | "viewer" = "editor") => ({
  id: "n1",
  name: "Base",
  filename: "base.nc",
  project_id: "p1",
  effective_role: effectiveRole,
  owner: { id: "u1", username: "alice" },
  created_at: "2026-01-01T00:00:00Z",
  record_size: 1024,
  record_missing: false,
  components_count: { Bus: 3 },
})

let http: FetchStub

beforeEach(() => {
  useDialogStore.getState().close()
  http = stubFetch()
})

const setup = ({
  mode = "server" as "server" | "local",
  effectiveRole = "editor" as "owner" | "editor" | "viewer",
} = {}) => {
  // The explicit auth block makes local mode single-user, the way it really runs.
  http.route("/api/v1/version/", {
    ...VERSION,
    mode,
    auth_enabled: mode === "server",
    auth: { ...VERSION.auth, enabled: mode === "server" },
  })
  http.route("/api/v1/auth/me", ME)
  http.route("/api/v1/networks/", {
    data: [network(effectiveRole)],
    meta: { total: 1, offset: 0, limit: 25, count: 1, owners: [{ id: "u1", username: "alice" }] },
  })
  http.route("/api/v1/projects/", { data: [], meta: LIST_META })

  const Wrapper = wrapper(testQueryClient(), ["/networks"])
  render(
    <Wrapper>
      <AuthProvider>
        <NetworksListPage />
      </AuthProvider>
    </Wrapper>,
  )
}

const dropFile = (name = "grid.nc") =>
  fireEvent.drop(screen.getByText("Networks"), {
    dataTransfer: { files: [new File(["netcdf"], name)], types: ["Files"] },
  })

describe("NetworksListPage on a server", () => {
  it("offers Import network and no visibility facet or assign menu", async () => {
    setup()
    expect(await screen.findByText("Base")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Import network" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /visibility/i })).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: /network actions/i }))
    expect(screen.queryByRole("menuitem", { name: /make (public|private)/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("menuitem", { name: /move to project/i })).not.toBeInTheDocument()
  })

  it("shows rename and delete to an editor", async () => {
    setup({ effectiveRole: "editor" })
    await screen.findByText("Base")
    await userEvent.click(screen.getByRole("button", { name: /network actions/i }))
    expect(await screen.findByRole("menuitem", { name: /rename/i })).toBeInTheDocument()
    expect(screen.getByRole("menuitem", { name: /delete/i })).toBeInTheDocument()
  })

  it("hides the row menu entirely from a viewer", async () => {
    setup({ effectiveRole: "viewer" })
    await screen.findByText("Base")
    expect(screen.queryByRole("button", { name: /network actions/i })).not.toBeInTheDocument()
  })

  it("opens the add dialog preloaded with a dropped file", async () => {
    setup()
    await screen.findByText("Base")
    dropFile()
    expect(useDialogStore.getState().open).toMatchObject({ kind: "uploadNetwork" })
  })

  it.each(["grid.nc", "grid.h5", "grid.xlsx"])("accepts a dropped %s file", async (name) => {
    setup()
    await screen.findByText("Base")
    dropFile(name)
    expect(useDialogStore.getState().open).toMatchObject({ kind: "uploadNetwork" })
  })

  it("rejects a dropped file with an unsupported extension", async () => {
    setup()
    await screen.findByText("Base")
    dropFile("notes.txt")
    expect(useDialogStore.getState().open).toBeNull()
  })

  it("offers a row action that downloads the network as .nc", async () => {
    setup()
    await screen.findByText("Base")
    await userEvent.click(screen.getByRole("button", { name: /network actions/i }))
    const download = await screen.findByRole("menuitem", { name: /download \.nc/i })
    expect(download).toHaveAttribute("href", "/api/v1/networks/n1/export")
  })
})

describe("NetworksListPage in local mode", () => {
  it("shows no visibility concept anywhere", async () => {
    setup({ mode: "local" })
    expect(await screen.findByText("Base")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /visibility/i })).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: /network actions/i }))
    expect(await screen.findByRole("menuitem", { name: /rename/i })).toBeInTheDocument()
    expect(
      screen.queryByRole("menuitem", { name: /make (public|private)/i }),
    ).not.toBeInTheDocument()
  })

  it("ignores a dropped file, there is no upload to feed it to", async () => {
    setup({ mode: "local" })
    await screen.findByText("Base")
    dropFile()
    expect(useDialogStore.getState().open).toBeNull()
  })
})
