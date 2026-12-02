/**
 * The projects manager. A project owns its contents, so what matters here is
 * that the list is readable, a row leads to the project, and the delete says
 * what it takes with it before it will run.
 */
import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes, useLocation } from "react-router"
import { beforeEach, describe, expect, it } from "vitest"
import { AppDialogs } from "@/shell"
import { useDialogStore } from "@/stores/dialogs"
import { useActiveSessions } from "@/features/assistant"
import type { components } from "@/lib/api/schema"
import {
  ME,
  VERSION,
  renderApp,
  stubFetch,
  apiRequests,
  type FetchStub,
  type RecordedRequest,
} from "@/test/query-harness"
import ProjectsListPage from "./ProjectsListPage"

const PROJECT_ID = "22222222-2222-2222-2222-222222222222"

const project = {
  id: PROJECT_ID,
  name: "Nordics 2040",
  description: "Scenario sweep for the Nordic zone",
  effective_role: "owner" as "owner" | "editor" | "viewer",
  instance_visible: false,
  via_admin: false,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  // A provisioned project has no path to show, the app owns its workdir.
  path: null as string | null,
  path_missing: false,
  name_is_default: false,
}

const contents = {
  runs: [
    {
      id: "r1",
      workflow: "pypsa-eur",
      status: "COMPLETED" as const,
      created_at: "2026-01-01T00:00:00Z",
    },
  ],
  reports: [
    {
      id: "p1",
      name: "Summary",
      slug: "report",
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
      network_paths: [],
    },
  ],
  sessions: [
    {
      id: "s1",
      name: "Chat about costs",
      model: null,
      project_id: "p1",
      updated_at: "2026-01-01T00:00:00Z",
    },
  ],
}

const model = (id: string, display_name: string): components["schemas"]["ModelSummary"] => ({
  id,
  display_name,
  status: "curated",
  description: "",
  repository: "https://example.org/repo",
  documentation: null,
  license: null,
  model_class: "",
  scope: "",
  resolution: "",
  sectors: [],
  currency: "",
  maintainers: [],
  pinned_ref: "v1",
  cards: 1,
  scorecards: 0,
})

const MODELS: components["schemas"]["ModelListResponse"] = {
  default_model: "alpha",
  models: [model("alpha", "Alpha"), model("beta", "Beta")],
}

let http: FetchStub

beforeEach(() => {
  useDialogStore.getState().close()
  useActiveSessions.setState({ activeSessions: {} })
  http = stubFetch()
})

function LocationProbe() {
  const { pathname } = useLocation()
  return <div data-testid="location">{pathname}</div>
}

const setup = ({
  projects = [project],
  agent = "unconfigured" as "unconfigured" | "ready",
  localFiles = false,
  authEnabled = true,
} = {}) => {
  http.route("/api/v1/projects/", {
    data: projects,
    meta: { total: projects.length, offset: 0, limit: 25, count: projects.length },
  })
  http.route("/api/v1/models/", MODELS)
  http.route(`/api/v1/projects/${PROJECT_ID}`, project)
  http.route(`/api/v1/projects/${PROJECT_ID}/contents`, contents)
  http.route(`/api/v1/projects/${PROJECT_ID}/networks`, {
    data: [
      {
        path: "networks/base.record",
        name: "base.nc",
        state: "ready",
        origin: "upload",
        version: "v1",
      },
    ],
  })

  renderApp(
    <>
      <Routes>
        <Route path="/projects" element={<ProjectsListPage />} />
        <Route path="/projects/:projectId" element={<div>project detail</div>} />
      </Routes>
      <AppDialogs />
      <LocationProbe />
    </>,
    {
      stub: http,
      route: "/projects",
      auth: {
        me: ME,
        version: {
          local_files: localFiles,
          auth: { ...VERSION.auth, enabled: authEnabled },
          agent,
        },
      },
    },
  )
}

const location = () => screen.getByTestId("location").textContent

describe("ProjectsListPage", () => {
  it("renders the server detail of a failed list through the boundary, and retry refetches", async () => {
    http.route("/api/v1/projects/", { detail: "Database unavailable" }, 500)
    http.route("/api/v1/models/", MODELS)
    renderApp(<ProjectsListPage />, { stub: http, route: "/projects" })
    expect(await screen.findByText("Database unavailable")).toBeInTheDocument()
    // The page's own boundary caught it, so the header survives.
    expect(screen.getByRole("heading", { name: "Projects" })).toBeInTheDocument()

    http.route("/api/v1/projects/", {
      data: [project],
      meta: { total: 1, offset: 0, limit: 25, count: 1 },
    })
    await userEvent.click(screen.getByRole("button", { name: /try again/i }))
    expect(await screen.findByText("Nordics 2040")).toBeInTheDocument()
  })

  it("lists the projects the API returns", async () => {
    setup()
    expect(await screen.findByText("Nordics 2040")).toBeInTheDocument()
    expect(screen.getByText("Scenario sweep for the Nordic zone")).toBeInTheDocument()
  })

  it("shows the role badge column on a server", async () => {
    setup()
    await screen.findByText("Nordics 2040")
    expect(screen.getByRole("columnheader", { name: /role/i })).toBeInTheDocument()
    expect(screen.getByRole("cell", { name: "Owner" })).toBeInTheDocument()
  })

  it("opens the project on a row click", async () => {
    setup()
    await userEvent.click(await screen.findByText("Nordics 2040"))
    await waitFor(() => expect(location()).toBe(`/projects/${PROJECT_ID}`))
  })

  it("gates the delete on the project name and shows what goes with it", async () => {
    setup()
    await screen.findByText("Nordics 2040")
    // Reached from the row menu rather than the row itself, which navigates.
    await userEvent.click(screen.getByRole("button", { name: /project actions/i }))
    await userEvent.click(await screen.findByRole("menuitem", { name: /delete/i }))

    const dialog = await screen.findByRole("alertdialog")
    expect(await within(dialog).findByText(/base\.nc/)).toBeInTheDocument()
    expect(within(dialog).getByText(/Summary/)).toBeInTheDocument()
    expect(within(dialog).getByText(/Chat about costs/)).toBeInTheDocument()

    const confirm = within(dialog).getByRole("button", { name: "Delete project" })
    expect(confirm).toBeDisabled()

    await userEvent.type(within(dialog).getByRole("textbox"), "Nordics 2040")
    expect(confirm).toBeEnabled()

    await userEvent.click(confirm)
    await waitFor(() =>
      expect(
        apiRequests(http).some(
          (r) => r.method === "DELETE" && r.path === `/api/v1/projects/${PROJECT_ID}`,
        ),
      ).toBe(true),
    )
  })

  it("renders the New project launcher and no name/visibility dialog is reachable", async () => {
    setup()
    await screen.findByText("Nordics 2040")
    expect(screen.getByRole("button", { name: /^new project$/i })).toBeInTheDocument()
    // Server mode has no filesystem to clone into, so no caret sits beside it.
    expect(
      screen.queryByRole("button", { name: /more ways to create a project/i }),
    ).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /create project/i })).not.toBeInTheDocument()
  })

  it("offers only Members to a viewer, no Settings or Delete", async () => {
    setup({ projects: [{ ...project, effective_role: "viewer" }] })
    await screen.findByText("Nordics 2040")
    await userEvent.click(screen.getByRole("button", { name: /project actions/i }))
    expect(await screen.findByRole("menuitem", { name: /members/i })).toBeInTheDocument()
    expect(screen.queryByRole("menuitem", { name: /settings/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("menuitem", { name: /delete/i })).not.toBeInTheDocument()
  })

  it("offers Members, Settings and Delete to an owner", async () => {
    setup()
    await screen.findByText("Nordics 2040")
    await userEvent.click(screen.getByRole("button", { name: /project actions/i }))
    expect(await screen.findByRole("menuitem", { name: /members/i })).toBeInTheDocument()
    expect(screen.getByRole("menuitem", { name: /settings/i })).toBeInTheDocument()
    expect(screen.getByRole("menuitem", { name: /delete/i })).toBeInTheDocument()
  })

  it("shows the empty state's own New project action with no projects, alongside the header's", async () => {
    setup({ projects: [] })

    expect(await screen.findByText("No projects yet")).toBeInTheDocument()
    expect(
      screen.getByText(/A project keeps the networks, runs, reports and chats/),
    ).toBeInTheDocument()
    // The header action and the empty state's own call to action, and nothing else.
    expect(screen.getAllByRole("button", { name: /^new project$/i })).toHaveLength(2)
  })
})

/** A registered project is the user's own directory, so the list shows its path and warns if it disappears. */
describe("ProjectsListPage with local files and no auth", () => {
  const registered = {
    ...project,
    name: "wf",
    path: "/home/ada/wf",
    path_missing: false,
  }

  it("offers Import project, which a deployment without local files has no filesystem for", async () => {
    setup({ localFiles: true, authEnabled: false })
    expect(await screen.findByRole("button", { name: /^import project$/i })).toBeInTheDocument()
  })

  it("keeps Import project off without local files", async () => {
    setup()
    await screen.findByText("Nordics 2040")
    expect(screen.queryByRole("button", { name: /^import project$/i })).not.toBeInTheDocument()
  })

  // The gates follow the capability, not the deployment mode.
  it("offers Import project and the role column on a server with local files", async () => {
    setup({ localFiles: true, authEnabled: true })
    expect(await screen.findByRole("button", { name: /^import project$/i })).toBeInTheDocument()
    expect(screen.getByRole("columnheader", { name: /role/i })).toBeInTheDocument()
    expect(screen.getByText(/share them as one/i)).toBeInTheDocument()
  })

  it("hides Import project but shows no roles when auth is off and local files are not offered", async () => {
    setup({ localFiles: false, authEnabled: false })
    await screen.findByText("Nordics 2040")
    expect(screen.queryByRole("button", { name: /^import project$/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("columnheader", { name: /role/i })).not.toBeInTheDocument()
  })

  it("names the directory a registered project runs in", async () => {
    setup({ localFiles: true, authEnabled: false, projects: [registered] })
    expect(await screen.findByText("/home/ada/wf")).toBeInTheDocument()
    expect(screen.queryByText(/directory missing/i)).not.toBeInTheDocument()
  })

  it("flags a directory that has gone away", async () => {
    setup({
      localFiles: true,
      authEnabled: false,
      projects: [{ ...registered, path_missing: true }],
    })
    expect(await screen.findByText(/directory missing/i)).toBeInTheDocument()
  })

  it("carries no role badges, since there is no one to share with", async () => {
    setup({ localFiles: true, authEnabled: false, projects: [registered] })
    await screen.findByText("wf")
    expect(screen.queryByRole("columnheader", { name: /role/i })).not.toBeInTheDocument()
    expect(screen.queryByText(/share them as one/i)).not.toBeInTheDocument()
  })

  it("offers a plain New project button with no split-button caret or clone dialog", async () => {
    setup({ localFiles: true, authEnabled: false, projects: [registered] })
    await screen.findByText("wf")

    expect(screen.getByRole("button", { name: /^new project$/i })).toBeInTheDocument()
    expect(
      screen.queryByRole("button", { name: /more ways to create a project/i }),
    ).not.toBeInTheDocument()
  })
})

/**
 * The one-click way into a project. It leaves only the project behind and lands
 * on the launch page, cloning no workflow. The first message opens the chat and
 * the assistant clones a workflow later.
 */
describe("ProjectsListPage new project launcher", () => {
  const NEW_ID = "44444444-4444-4444-4444-444444444444"

  const workflowPosts = () =>
    apiRequests(http).filter(
      (r) => r.method === "POST" && r.path === `/api/v1/projects/${NEW_ID}/workflow`,
    )

  it("creates the project without a name, the backend assigning the placeholder", async () => {
    setup({ projects: [] })
    // The header action and the empty state's own call to action share a name.
    const [launcher] = await screen.findAllByRole("button", { name: /^new project$/i })
    // The empty state shows before the provider reads the viewer, which would take the queued reply.
    await waitFor(() => expect(http.requests.some((r) => r.path === "/api/v1/auth/me")).toBe(true))

    http.reply({ ...project, id: NEW_ID, name: "Untitled project 1", name_is_default: true })

    await userEvent.click(launcher)

    await waitFor(() => expect(location()).toBe(`/projects/${NEW_ID}`))
    const post = apiRequests(http).find(
      (r) => r.method === "POST" && r.path === "/api/v1/projects/",
    )
    expect(post?.body).toEqual({ model: "alpha" })
    expect(useDialogStore.getState().open).toBeNull()
  })

  it("preselects the default model and sends the one picked", async () => {
    setup()
    await screen.findByText("Nordics 2040")
    const select = await screen.findByRole("combobox", { name: "Model" })
    await waitFor(() => expect(select).toHaveTextContent("Alpha"))

    await userEvent.click(select)
    await userEvent.click(await screen.findByRole("option", { name: "Beta" }))
    http.reply({ ...project, id: NEW_ID, name: "Untitled project 1" })
    await userEvent.click(screen.getByRole("button", { name: /^new project$/i }))

    await waitFor(() => expect(location()).toBe(`/projects/${NEW_ID}`))
    const post = apiRequests(http).find(
      (r) => r.method === "POST" && r.path === "/api/v1/projects/",
    )
    expect(post?.body).toEqual({ model: "beta" })
  })

  it("creates only the project and never clones a workflow", async () => {
    setup({ agent: "ready" })
    await screen.findByText("Nordics 2040")

    http.reply({ ...project, id: NEW_ID, name: "Untitled project 1" })

    await userEvent.click(screen.getByRole("button", { name: /^new project$/i }))

    await waitFor(() => expect(location()).toBe(`/projects/${NEW_ID}`))
    // No workflow is cloned at creation, so the workflow endpoint is never hit.
    expect(workflowPosts()).toHaveLength(0)
    expect(
      apiRequests(http).filter((r) => r.method === "POST" && r.path === "/api/v1/projects/"),
    ).toHaveLength(1)
  })

  it("leaves no session behind, so the workspace opens on the launch page", async () => {
    setup({ agent: "ready" })
    await screen.findByText("Nordics 2040")

    http.route(
      "/api/v1/agent/sessions/",
      { id: "s9", name: "New session", project_id: NEW_ID },
      200,
    )
    http.reply({ ...project, id: NEW_ID, name: "Untitled project 1" })

    await userEvent.click(screen.getByRole("button", { name: /^new project$/i }))

    await waitFor(() => expect(location()).toBe(`/projects/${NEW_ID}`))
    expect(useActiveSessions.getState().activeSessions[NEW_ID]).toBeUndefined()
    expect(
      apiRequests(http).filter((r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/"),
    ).toHaveLength(0)
  })

  it("disables the launcher only while the create POST is in flight", async () => {
    setup({ agent: "ready" })
    await screen.findByText("Nordics 2040")

    let release!: () => void
    const gate = new Promise<void>((resolve) => (release = resolve))
    http.route(
      "/api/v1/projects/",
      async (request: RecordedRequest) => {
        if (request.method !== "POST")
          return { data: [project], meta: { total: 1, offset: 0, limit: 25, count: 1 } }
        await gate
        return { ...project, id: NEW_ID, name: "Untitled project 1" }
      },
      200,
    )

    const launcher = screen.getByRole("button", { name: /^new project$/i })
    expect(launcher).toBeEnabled()
    await userEvent.click(launcher)
    await waitFor(() =>
      expect(screen.getByRole("button", { name: /^new project$/i })).toBeDisabled(),
    )

    release()
    await waitFor(() => expect(location()).toBe(`/projects/${NEW_ID}`))
  })
})
