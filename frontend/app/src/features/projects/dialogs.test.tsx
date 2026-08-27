/**
 * Both project dialogs read the project by id, so both have a window before it
 * arrives. What is pinned here is that neither offers anything in that window.
 * A delete with no name to type is an ungated delete, and a form seeded from a
 * missing project would freeze empty values over the real ones.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { AuthProvider } from "@/stores/auth"
import { stubFetch, testQueryClient, wrapper } from "@/test/query-harness"
import { DeleteProjectDialog, EditProjectDialog } from "./dialogs"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const PROJECT_ID = "22222222-2222-2222-2222-222222222222"

/** Every request hangs, which holds the dialogs in their loading state. */
const stallFetch = () => vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>(() => {})))

beforeEach(() => {
  stallFetch()
})

const renderDialog = (ui: React.ReactNode) => {
  const Wrapper = wrapper(testQueryClient())
  render(
    <Wrapper>
      <AuthProvider>{ui}</AuthProvider>
    </Wrapper>,
  )
}

describe("project dialogs while the project is still loading", () => {
  it("keeps the delete gated, since there is no name to type yet", async () => {
    renderDialog(<DeleteProjectDialog projectId={PROJECT_ID} onOpenChange={vi.fn()} />)
    expect(await screen.findByRole("button", { name: "Delete project" })).toBeDisabled()
  })

  it("holds the edit form back rather than seeding it from nothing", async () => {
    renderDialog(<EditProjectDialog projectId={PROJECT_ID} open onOpenChange={vi.fn()} />)
    await screen.findByText("Project settings")
    expect(screen.queryByLabelText("Name")).not.toBeInTheDocument()
  })
})

describe("the publish warning", () => {
  it("counts the reports and chats a publish would expose, not just the networks", async () => {
    const http = stubFetch()
    http.route("/api/v1/version/", { version: "1.0.0", mode: "server", auth_enabled: true, demo_mode: false, runs_enabled: false })
    http.route(`/api/v1/projects/${PROJECT_ID}`, {
      id: PROJECT_ID,
      user_id: "u1",
      name: "Nordics",
      description: null,
      visibility: "private",
      created_at: "2025-01-01T00:00:00Z",
      updated_at: "2025-01-01T00:00:00Z",
    })
    http.route(`/api/v1/projects/${PROJECT_ID}/contents`, {
      networks: [{ id: "n1", name: "Base" }],
      runs: [],
      reports: [
        { id: "r1", name: "Q1" },
        { id: "r2", name: "Q2" },
      ],
      sessions: [{ id: "s1", name: "chat" }],
    })
    http.route("/api/v1/networks/", { data: [], meta: { total: 0 } })

    renderDialog(<EditProjectDialog projectId={PROJECT_ID} open onOpenChange={vi.fn()} />)
    await userEvent.click(await screen.findByRole("switch", { name: "Public project" }))

    expect(await screen.findByText(/2 reports and 1 chat/i)).toBeInTheDocument()
  })
})
