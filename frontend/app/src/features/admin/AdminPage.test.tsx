/**
 * Route-level wiring only, an admin visiting /admin/models sees the Models
 * tab. AgentModelsPanel's own behaviour is exercised in its own test file.
 */
import { QueryClientProvider } from "@tanstack/react-query"
import { MemoryRouter, Route, Routes } from "react-router"
import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { AuthContext, type AuthState } from "@/stores/auth"
import { stubFetch, testQueryClient } from "@/test/query-harness"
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

function renderAt(path: string) {
  stubFetch()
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
}

describe("AdminPage", () => {
  it("renders the Models tab at /admin/models", async () => {
    renderAt("/admin/models")
    expect(await screen.findByLabelText("Base URL")).toBeInTheDocument()
    expect(screen.getByRole("tab", { name: "Models" })).toHaveAttribute("aria-selected", "true")
  })
})
