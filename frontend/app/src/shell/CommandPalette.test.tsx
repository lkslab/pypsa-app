/**
 * Covers the palette's user-facing contract. Ctrl+K opens it, typing
 * fuzzy-filters the command list, arrows plus Enter run the highlighted
 * command and close the dialog, and a hopeless query shows the empty state.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { MemoryRouter, useLocation } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { AuthContext, type AuthState } from "@/stores/auth"
import { useDialogStore } from "@/stores/dialogs"
import { groupsOf, useTabStore } from "@/workspace"
import { useThemeStore } from "@/lib/theme"
import { EMPTY_CONTENTS, LIST_META, RUN, stubFetch, testQueryClient, wrapper } from "@/test/query-harness"
import { SidebarProvider, useSidebar } from "@/components/ui/sidebar"
import * as commandsModule from "./commands"
import { CommandPalette } from "./CommandPalette"
import { useShellStore } from "./store"

function SidebarState() {
  return <div data-testid="sidebar-open">{String(useSidebar().open)}</div>
}

const setup = () => {
  const http = stubFetch()
  const Wrapper = wrapper(testQueryClient())
  render(
    <SidebarProvider>
      <CommandPalette />
      <SidebarState />
    </SidebarProvider>,
    { wrapper: Wrapper },
  )
  return http
}

const projectList = (id: string, role: "owner" | "editor" | "viewer") => ({
  data: [
    {
      id,
      name: "Alpha",
      effective_role: role,
      instance_visible: false,
      via_admin: false,
      path_missing: false,
      name_is_default: false,
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    },
  ],
  meta: { total: 1, offset: 0, limit: 100, count: 1 },
})

const runImportNetwork = async () => {
  const user = userEvent.setup()
  await user.keyboard("{Control>}k{/Control}")
  await user.type(screen.getByPlaceholderText(/type a command/i), "Upload network")
  await user.click(await screen.findByRole("option", { name: "Upload network" }))
}

vi.mock("./commands", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./commands")>()
  return { ...actual, groupedCommands: vi.fn(actual.groupedCommands) }
})

beforeEach(() => {
  useShellStore.setState({ paletteOpen: false })
  useThemeStore.setState({ theme: "system", isDark: false })
  useDialogStore.setState({ open: null })
})

afterEach(() => {
  useTabStore.setState({ activeProjectId: null })
})

describe("CommandPalette", () => {
  it("opens on Ctrl+K and closes on a second Ctrl+K", async () => {
    const user = userEvent.setup()
    setup()
    expect(screen.queryByPlaceholderText(/type a command/i)).not.toBeInTheDocument()
    await user.keyboard("{Control>}k{/Control}")
    expect(screen.getByPlaceholderText(/type a command/i)).toBeInTheDocument()
    await user.keyboard("{Control>}k{/Control}")
    await waitFor(() =>
      expect(screen.queryByPlaceholderText(/type a command/i)).not.toBeInTheDocument(),
    )
  })

  it("lists Toggle sidebar off the workspace route and toggles the provider", async () => {
    const user = userEvent.setup()
    setup()
    expect(screen.getByTestId("sidebar-open")).toHaveTextContent("true")
    await user.keyboard("{Control>}k{/Control}")
    await user.click(await screen.findByRole("option", { name: /^Toggle sidebar/ }))
    expect(screen.getByTestId("sidebar-open")).toHaveTextContent("false")
  })

  it("closes on Escape", async () => {
    const user = userEvent.setup()
    setup()
    await user.keyboard("{Control>}k{/Control}")
    await user.keyboard("{Escape}")
    await waitFor(() =>
      expect(screen.queryByPlaceholderText(/type a command/i)).not.toBeInTheDocument(),
    )
  })

  it("fuzzy-filters commands as the user types", async () => {
    const user = userEvent.setup()
    setup()
    await user.keyboard("{Control>}k{/Control}")
    expect(screen.getByRole("option", { name: "Upload network" })).toBeInTheDocument()
    await user.type(screen.getByPlaceholderText(/type a command/i), "thm lgh")
    expect(screen.getByRole("option", { name: "Theme: light" })).toBeInTheDocument()
    expect(screen.queryByRole("option", { name: "Upload network" })).not.toBeInTheDocument()
  })

  it("runs the arrow-selected command on Enter and closes", async () => {
    const user = userEvent.setup()
    setup()
    await user.keyboard("{Control>}k{/Control}")
    await user.type(screen.getByPlaceholderText(/type a command/i), "theme:")
    // Equal scores keep declaration order (Light, Dark, System), so one step down is Dark.
    await user.keyboard("{ArrowDown}{Enter}")
    expect(useThemeStore.getState().theme).toBe("dark")
    await waitFor(() =>
      expect(screen.queryByPlaceholderText(/type a command/i)).not.toBeInTheDocument(),
    )
  })

  it("shows the empty state when nothing matches", async () => {
    const user = userEvent.setup()
    setup()
    await user.keyboard("{Control>}k{/Control}")
    await user.type(screen.getByPlaceholderText(/type a command/i), "zzzzqqqq")
    expect(screen.getByText("No results found.")).toBeInTheDocument()
    expect(screen.queryByRole("option")).not.toBeInTheDocument()
  })
})

describe("Upload network project scoping", () => {
  it("omits the active project when the caller can only view it, since the upload would only 403", async () => {
    const http = setup()
    http.route("/api/v1/projects/", projectList("p1", "viewer"))
    useTabStore.setState({ activeProjectId: "p1" })

    await runImportNetwork()

    expect(useDialogStore.getState().open).toEqual({ kind: "uploadNetwork", projectId: undefined })
  })

  it("names the active project when the caller can edit it", async () => {
    const http = setup()
    http.route("/api/v1/projects/", projectList("p1", "editor"))
    useTabStore.setState({ activeProjectId: "p1" })

    await runImportNetwork()

    expect(useDialogStore.getState().open).toEqual({ kind: "uploadNetwork", projectId: "p1" })
  })
})

describe("Chat sessions in the palette", () => {
  it("surfaces a session of the active project as an Open chat entry", async () => {
    const http = setup()
    http.route("/api/v1/projects/", projectList("p1", "editor"))
    http.route("/api/v1/projects/p1/contents", { ...EMPTY_CONTENTS, sessions: [{ id: "s1", name: "Grid tweaks", model: null, project_id: "p1", updated_at: "2026-01-01T00:00:00Z" }] })
    useTabStore.setState({ activeProjectId: "p1" })

    const user = userEvent.setup()
    await user.keyboard("{Control>}k{/Control}")
    await user.type(screen.getByPlaceholderText(/type a command/i), "Grid tweaks")

    expect(await screen.findByRole("option", { name: "Grid tweaks" })).toBeInTheDocument()
  })
})

const AUTH: AuthState = {
  mode: "authenticated",
  deploymentMode: "server",
  user: null,
  version: null,
  runsEnabled: true,
  agent: "unconfigured",
  agentModels: [],
  execEnabled: false,
  setupRequired: false,
  registrationEnabled: false,
  passwordLoginEnabled: true,
  oidcEnabled: false,
  oidcProviderName: null,
  isAdmin: false,
  canAdminister: false,
  canConfigureModels: false,
  sharing: { instanceVisible: false, memberLookup: false },
}

function Path() {
  return <div data-testid="path">{useLocation().pathname}</div>
}

const REF = { created_at: "2026-01-01T00:00:00Z" }

const runRow = (id: string, projectId: string, configfile: string) => ({
  ...RUN,
  id,
  project_id: projectId,
  configfile,
})

/** Serves project A's contents and runs, plus another project's rows on the global endpoints. */
const setupScoped = () => {
  const http = stubFetch()
  render(
    <AuthContext.Provider value={AUTH}>
      <MemoryRouter initialEntries={["/"]}>
        <QueryClientProvider client={testQueryClient()}>
          <SidebarProvider>
            <CommandPalette />
          </SidebarProvider>
          <Path />
        </QueryClientProvider>
      </MemoryRouter>
    </AuthContext.Provider>,
  )
  http.route("/api/v1/projects/", projectList("A", "editor"))
  http.route("/api/v1/projects/A/contents", {
    ...EMPTY_CONTENTS,
    reports: [{ id: "ra", name: "Alpha summary", network_paths: [], updated_at: REF.created_at, ...REF }],
    sessions: [{ id: "sa", name: "Alpha chat", model: null, project_id: "A", updated_at: "2026-01-01T00:00:00Z" }],
  })
  http.route("/api/v1/projects/B/networks", {
    data: [{ path: "networks/nb.record", name: "Beta grid", state: "ready", origin: "upload", version: "v1" }],
  })
  http.route("/api/v1/projects/A/networks", {
    data: [{ path: "networks/na.record", name: "Alpha grid", state: "ready", origin: "upload", version: "v1" }],
  })
  http.route("/api/v1/runs/", (req) => {
    const mine = req.url.includes("%22A%22") || req.url.includes('"A"')
    const rows = mine
      ? Array.from({ length: 60 }, (_, i) => runRow(`run${i + 1}`, "A", `config/alpha-${i + 1}.yaml`))
      : [runRow("runb", "B", "config/beta.yaml")]
    return { data: rows, meta: { ...LIST_META, total: rows.length, count: rows.length } }
  })
  return http
}

const search = async (text: string) => {
  const user = userEvent.setup()
  await user.keyboard("{Control>}k{/Control}")
  await user.type(screen.getByPlaceholderText(/type a command/i), text)
  return user
}

describe("Project-scoped palette", () => {
  it("finds the open project's network, report, run and session", async () => {
    setupScoped()
    useTabStore.setState({ activeProjectId: "A" })

    await search("Alpha")
    expect(await screen.findByRole("option", { name: "Alpha grid" })).toBeInTheDocument()
    expect(await screen.findByRole("option", { name: "Alpha summary" })).toBeInTheDocument()
    expect(await screen.findByRole("option", { name: "Alpha chat" })).toBeInTheDocument()
    expect(await screen.findByRole("option", { name: "alpha-1.yaml" })).toBeInTheDocument()
  })

  it("reaches every run of the project, past the old 50-run cap", async () => {
    setupScoped()
    useTabStore.setState({ activeProjectId: "A" })

    await search("alpha-60.yaml")
    expect(await screen.findByRole("option", { name: "alpha-60.yaml" })).toBeInTheDocument()
  })

  it("never lists another project's networks or runs", async () => {
    setupScoped()
    useTabStore.setState({ activeProjectId: "A" })

    await search("Beta")
    await screen.findByText("No results found.")
    expect(screen.queryByRole("option", { name: "Beta grid" })).not.toBeInTheDocument()
    expect(screen.queryByRole("option", { name: "beta.yaml" })).not.toBeInTheDocument()
  })

  it("offers projects and static commands, but no project entries, with no project open", async () => {
    setupScoped()

    const user = userEvent.setup()
    await user.keyboard("{Control>}k{/Control}")
    expect(await screen.findByRole("option", { name: "Alpha" })).toBeInTheDocument()
    expect(screen.getByRole("option", { name: "Settings" })).toBeInTheDocument()
    for (const name of ["Alpha grid", "Beta grid", "Alpha summary", "Alpha chat", "beta.yaml"]) {
      expect(screen.queryByRole("option", { name })).not.toBeInTheDocument()
    }
  })

  it("opens the Settings dialog in place from the Settings command", async () => {
    setupScoped()

    const user = await search("Settings")
    await user.click(await screen.findByRole("option", { name: "Settings" }))
    expect(useDialogStore.getState().open).toEqual({ kind: "settings", section: undefined })
    expect(screen.getByTestId("path")).toHaveTextContent(/^\/$/)
  })

  it("opens a picked report as a tab in the active project", async () => {
    setupScoped()
    useTabStore.setState({ activeProjectId: "A" })

    const user = await search("Alpha summary")
    await user.click(await screen.findByRole("option", { name: "Alpha summary" }))
    await waitFor(() =>
      expect(groupsOf(useTabStore.getState())[0].entries.map((e) => e.key)).toEqual(["report:ra"]),
    )
    expect(screen.getByTestId("path")).toHaveTextContent(/^\/$/)
  })

  it("groups entities as Open report, Open network, Open run, Open chat", async () => {
    setupScoped()
    useTabStore.setState({ activeProjectId: "A" })

    const user = userEvent.setup()
    await user.keyboard("{Control>}k{/Control}")
    await screen.findByRole("option", { name: "alpha-1.yaml" })
    const headings = screen.getAllByText(/^Open /).map((e) => e.textContent)
    expect(headings).toEqual(["Open report", "Open network", "Open run", "Open chat"])
  })

  it("keeps the list across re-renders and refreshes it on a tab-store change", async () => {
    setupScoped()
    useTabStore.setState({ activeProjectId: "A" })
    const spy = vi.mocked(commandsModule.groupedCommands)

    const user = await search("Alpha")
    await screen.findByRole("option", { name: "Alpha summary" })
    const built = spy.mock.calls.length
    await user.type(screen.getByPlaceholderText(/type a command/i), " grid")
    expect(spy.mock.calls.length).toBe(built)

    await user.click(await screen.findByRole("option", { name: "Alpha grid" }))
    await waitFor(() => expect(spy.mock.calls.length).toBeGreaterThan(built))
  })
})
