/** The admin projects list is read-only: it shows who owns what and how much is in it, and a row leads to the project. */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes, useLocation } from "react-router"
import { beforeEach, describe, expect, it } from "vitest"
import { renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { ProjectsTab } from "./ProjectsTab"

const PROJECT_ID = "33333333-3333-3333-3333-333333333333"

const project = {
  id: PROJECT_ID,
  name: "Nordics 2040",
  instance_visible: false,
  owners: [{ id: "u1", username: "maggie" }],
  member_count: 3,
  run_count: 5,
  report_count: 1,
  session_count: 4,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-02T00:00:00Z",
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

function LocationProbe() {
  const { pathname } = useLocation()
  return <div data-testid="location">{pathname}</div>
}

const setup = (projects: (typeof project)[] = [project]) => {
  http.route("/api/v1/admin/projects", {
    data: projects,
    meta: { count: projects.length, limit: 25, offset: 0, total: projects.length },
  })
  renderApp(
    <>
      <Routes>
        <Route path="/admin/projects" element={<ProjectsTab />} />
        <Route path="/projects/:projectId" element={<div>project detail</div>} />
      </Routes>
      <LocationProbe />
    </>,
    { route: "/admin/projects", stub: http },
  )
}

const location = () => screen.getByTestId("location").textContent

describe("ProjectsTab", () => {
  it("lists a project's name, owners, member count and content counts", async () => {
    setup()
    expect(await screen.findByText("Nordics 2040")).toBeInTheDocument()
    expect(screen.getByText("maggie")).toBeInTheDocument()
    expect(screen.getByText("3")).toBeInTheDocument()
    expect(screen.getByText("5 runs · 1 reports · 4 chats")).toBeInTheDocument()
  })

  it("joins multiple owners with a comma", async () => {
    setup([
      {
        ...project,
        owners: [
          { id: "u1", username: "maggie" },
          { id: "u2", username: "bob" },
        ],
      },
    ])
    expect(await screen.findByText("maggie, bob")).toBeInTheDocument()
  })

  it("shows the globe for an instance-visible project", async () => {
    setup([{ ...project, instance_visible: true }])
    await screen.findByText("Nordics 2040")
    expect(screen.getByLabelText("Visible to everyone on this instance")).toBeInTheDocument()
  })

  it("shows no globe when the project isn't instance-visible", async () => {
    setup()
    await screen.findByText("Nordics 2040")
    expect(screen.queryByLabelText("Visible to everyone on this instance")).not.toBeInTheDocument()
  })

  it("navigates to the project on a row click", async () => {
    setup()
    await userEvent.click(await screen.findByText("Nordics 2040"))
    await waitFor(() => expect(location()).toBe(`/projects/${PROJECT_ID}`))
  })

  it("offers a search box bound to filter_q", async () => {
    setup()
    await screen.findByText("Nordics 2040")
    expect(screen.getByPlaceholderText("Search projects…")).toBeInTheDocument()
  })

  it("shows an empty state with no projects", async () => {
    setup([])
    expect(await screen.findByText(/no projects/i)).toBeInTheDocument()
  })

  it("offers to clear filters when q matches nothing", async () => {
    http.route("/api/v1/admin/projects", {
      data: [],
      meta: { count: 0, limit: 25, offset: 0, total: 0 },
    })
    renderApp(<ProjectsTab />, { stub: http, route: "/?q=zzz" })
    expect(await screen.findByText("No projects match this filter.")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Clear filters" })).toBeInTheDocument()
  })
})
