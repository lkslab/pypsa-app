/**
 * Route-level wiring only, an admin visiting /admin/models sees the Models
 * tab. AgentModelsPanel's own behaviour is exercised in its own test file.
 */
import { QueryClientProvider } from "@tanstack/react-query"
import { MemoryRouter, Route, Routes } from "react-router"
import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { AuthContext, type AuthState } from "@/stores/auth"
import { LIST_META, stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import AdminPage from "./AdminPage"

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
  canAdminister: true,
  canConfigureModels: true,
  sharing: { instanceVisible: false, memberLookup: false },
}

function renderAt(path: string, routes?: (http: FetchStub) => void): FetchStub {
  const http = stubFetch()
  routes?.(http)
  const client = testQueryClient()
  render(
    <AuthContext.Provider value={AUTH}>
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[path]}>
          <Routes>
            <Route path="admin/:resource" element={<AdminPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>
    </AuthContext.Provider>,
  )
  return http
}

describe("AdminPage", () => {
  it("renders the Models tab at /admin/models", async () => {
    renderAt("/admin/models")
    expect(await screen.findByLabelText("Base URL")).toBeInTheDocument()
    expect(screen.getByRole("tab", { name: "Models" })).toHaveAttribute("aria-selected", "true")
  })

  it("renders the Feedback tab at /admin/feedback", async () => {
    renderAt("/admin/feedback", (http) => http.route("/api/v1/admin/feedback", { data: [], meta: LIST_META }))
    expect(await screen.findByText(/no feedback/i)).toBeInTheDocument()
    expect(screen.getByRole("tab", { name: "Feedback" })).toHaveAttribute("aria-selected", "true")
  })

  it("lists the resource bar from Users through Feedback and marks the routed one selected", async () => {
    renderAt("/admin/models")
    await screen.findByLabelText("Base URL")
    const tabs = screen.getAllByRole("tab").map((tab) => tab.textContent)
    expect(tabs).toEqual(["Users", "Projects", "Runs", "Backends", "Sessions", "Models", "Feedback"])
    expect(screen.getByRole("tab", { name: "Models" })).toHaveAttribute("aria-selected", "true")
  })

  it("falls back to Users on the withdrawn /admin/networks resource", async () => {
    renderAt("/admin/networks")
    expect(await screen.findByRole("tab", { name: "Users" })).toHaveAttribute("aria-selected", "true")
    expect(screen.queryByRole("tab", { name: "Networks" })).not.toBeInTheDocument()
  })

  it("navigates to /admin/runs and renders the Runs tab when Runs is clicked", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    const http = renderAt("/admin/users")
    http.route("/api/v1/admin/runs", { data: [], meta: LIST_META })
    await screen.findByRole("tab", { name: "Users" })
    await userEvent.click(screen.getByRole("tab", { name: "Runs" }))
    expect(screen.getByRole("tab", { name: "Runs" })).toHaveAttribute("aria-selected", "true")
    expect(await screen.findByRole("table")).toBeInTheDocument()
  })
})
