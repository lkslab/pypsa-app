/**
 * The projects manager. A project owns its contents, so what matters here is
 * that the list is readable, a row leads to the project, and the delete says
 * what it takes with it before it will run.
 */
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes, useLocation } from "react-router"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { AppDialogs } from "@/components/shell/AppDialogs"
import { AuthProvider } from "@/stores/auth-provider"
import { useDialogStore } from "@/stores/dialogs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { ME, VERSION, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import ProjectsListPage from "./ProjectsListPage"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const PROJECT_ID = "22222222-2222-2222-2222-222222222222"

const project = {
  id: PROJECT_ID,
  user_id: "33333333-3333-3333-3333-333333333333",
  name: "Nordics 2040",
  description: "Scenario sweep for the Nordic zone",
  visibility: "private" as const,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  // A provisioned project has no path to show, the app owns its workdir.
  path: null as string | null,
  path_missing: false,
}

const contents = {
  networks: [{ id: "n1", name: "base.nc" }],
  runs: [{ id: "r1", workflow: "pypsa-eur", status: "COMPLETED" as const }],
  reports: [{ id: "p1", name: "Summary" }],
  sessions: [{ id: "s1", name: "Chat about costs" }],
}

let http: FetchStub

beforeEach(() => {
  useDialogStore.getState().close()
  useWorkspaceLayout.setState({ activeSessions: {} })
  http = stubFetch()
})

function LocationProbe() {
  const { pathname } = useLocation()
  return <div data-testid="location">{pathname}</div>
}

const setup = ({
  projects = [project],
  agent = "unavailable" as "unavailable" | "unconfigured" | "ready",
  mode = "server" as "server" | "local",
} = {}) => {
  http.route("/api/v1/version/", { ...VERSION, mode, agent })
  http.route("/api/v1/auth/me", { ...ME, id: project.user_id })
  http.route("/api/v1/projects/", {
    data: projects,
    meta: { total: projects.length, offset: 0, limit: 25, count: projects.length },
  })
  http.route(`/api/v1/projects/${PROJECT_ID}`, project)
  http.route(`/api/v1/projects/${PROJECT_ID}/contents`, contents)

  const Wrapper = wrapper(testQueryClient(), ["/projects"])
  render(
    <Wrapper>
      <AuthProvider>
        <Routes>
          <Route path="/projects" element={<ProjectsListPage />} />
          <Route path="/projects/:projectId" element={<div>project detail</div>} />
        </Routes>
        <AppDialogs />
        <LocationProbe />
      </AuthProvider>
    </Wrapper>,
  )
}

const location = () => screen.getByTestId("location").textContent

describe("ProjectsListPage", () => {
  it("lists the projects the API returns", async () => {
    setup()
    expect(await screen.findByText("Nordics 2040")).toBeInTheDocument()
    expect(screen.getByText("Scenario sweep for the Nordic zone")).toBeInTheDocument()
  })

  it("offers the visibility facet and column on a server", async () => {
    setup()
    await screen.findByText("Nordics 2040")
    expect(screen.getByRole("button", { name: /visibility/i })).toBeInTheDocument()
    expect(screen.getByRole("columnheader", { name: /visibility/i })).toBeInTheDocument()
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
        http.requests.some((r) => r.method === "DELETE" && r.path === `/api/v1/projects/${PROJECT_ID}`),
      ).toBe(true),
    )
  })

  it("creates a project and reloads the list", async () => {
    setup()
    await screen.findByText("Nordics 2040")
    await userEvent.click(screen.getByRole("button", { name: /create project/i }))

    const dialog = await screen.findByRole("dialog")
    await userEvent.type(within(dialog).getByLabelText(/name/i), "Baltics")
    await userEvent.click(within(dialog).getByRole("button", { name: /create/i }))

    await waitFor(() => {
      const post = http.requests.find((r) => r.method === "POST" && r.path === "/api/v1/projects/")
      expect(post?.body).toMatchObject({ name: "Baltics" })
    })
    // The list is stale after a create, so it must go back for it.
    await waitFor(() =>
      expect(
        http.requests.filter((r) => r.method === "GET" && r.path === "/api/v1/projects/").length,
      ).toBeGreaterThan(1),
    )
  })
})

/** A registered project is the user's own directory, so the list shows its path and warns if it disappears. */
describe("ProjectsListPage in local mode", () => {
  const registered = { ...project, name: "wf", path: "/home/ada/wf", path_missing: false }

  it("offers Open from disk, which server mode has no filesystem for", async () => {
    setup({ mode: "local" })
    expect(await screen.findByRole("button", { name: /^open from disk$/i })).toBeInTheDocument()
  })

  it("keeps Open from disk off a server", async () => {
    setup()
    await screen.findByText("Nordics 2040")
    expect(screen.queryByRole("button", { name: /^open from disk$/i })).not.toBeInTheDocument()
  })

  it("names the directory a registered project runs in", async () => {
    setup({ mode: "local", projects: [registered] })
    expect(await screen.findByText("/home/ada/wf")).toBeInTheDocument()
    expect(screen.queryByText(/directory missing/i)).not.toBeInTheDocument()
  })

  it("flags a directory that has gone away", async () => {
    setup({ mode: "local", projects: [{ ...registered, path_missing: true }] })
    expect(await screen.findByText(/directory missing/i)).toBeInTheDocument()
  })

  it("carries no visibility concept, since there is no one to share with", async () => {
    setup({ mode: "local", projects: [registered] })
    await screen.findByText("wf")
    expect(screen.queryByRole("button", { name: /visibility/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("columnheader", { name: /visibility/i })).not.toBeInTheDocument()
    expect(screen.queryByText(/share them as one/i)).not.toBeInTheDocument()
  })
})

/**
 * The one-click way into a chat. It has to leave behind a project, a session
 * inside it, and a record of that session, or the workspace it opens comes up on
 * an empty chat pane.
 */
describe("ProjectsListPage new chat", () => {
  const NEW_ID = "44444444-4444-4444-4444-444444444444"

  it("makes a project, a session in it, and opens the workspace on that session", async () => {
    setup({ agent: "ready" })
    await screen.findByText("Nordics 2040")

    // The standing body answers the POST that creates the session, off the GET schema.
    http.route("/api/v1/agent/sessions/", { id: "s9", name: "New session", project_id: NEW_ID }, 200)
    http.reply({ ...project, id: NEW_ID, name: "Untitled project" })
    await userEvent.click(screen.getByRole("button", { name: /start chat/i }))

    await waitFor(() => expect(location()).toBe(`/projects/${NEW_ID}`))
    const posts = http.requests.filter((r) => r.method === "POST")
    expect(posts.find((r) => r.path === "/api/v1/projects/")?.body).toEqual({
      name: "Untitled project",
      visibility: "private",
    })
    expect(posts.find((r) => r.path === "/api/v1/agent/sessions/")?.body).toEqual({
      project_id: NEW_ID,
    })
    expect(useWorkspaceLayout.getState().activeSessions[NEW_ID]).toBe("s9")
  })

  it("stays out of the way while the assistant is unconfigured", async () => {
    setup({ agent: "unconfigured" })
    await screen.findByText("Nordics 2040")
    expect(screen.queryByRole("button", { name: /start chat/i })).not.toBeInTheDocument()
  })

  it("stays out of the way where the instance has no assistant", async () => {
    setup({ agent: "unavailable" })
    await screen.findByText("Nordics 2040")
    expect(screen.queryByRole("button", { name: /start chat/i })).not.toBeInTheDocument()
  })
})
