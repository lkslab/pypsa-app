/**
 * Route-level wiring only, an admin visiting /admin/models sees the Models
 * tab. AgentModelsPanel's own behaviour is exercised in its own test file.
 */
import { QueryClientProvider } from "@tanstack/react-query"
import { MemoryRouter, Route, Routes } from "react-router"
import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { AuthContext, type AuthState } from "@/stores/auth"
import { stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import AdminPage from "./AdminPage"

const AUTH: AuthState = {
  mode: "authenticated",
  deploymentMode: "server",
  user: null,
  version: null,
  runsEnabled: true,
  agent: "unavailable",
  agentModels: [],
  execEnabled: false,
  setupRequired: false,
  registrationEnabled: false,
  passwordLoginEnabled: true,
  oidcEnabled: false,
  oidcProviderName: null,
  isAdmin: false,
  canAdminister: true,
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
    renderAt("/admin/feedback", (http) =>
      http.route("/api/v1/admin/feedback", { data: [], meta: { count: 0, limit: 25, offset: 0, total: 0 } }),
    )
    expect(await screen.findByText(/no feedback/i)).toBeInTheDocument()
    expect(screen.getByRole("tab", { name: "Feedback" })).toHaveAttribute("aria-selected", "true")
  })
})
