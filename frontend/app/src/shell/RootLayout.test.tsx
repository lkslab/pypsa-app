/** The auth gate: anonymous users go to login, a fresh install to setup. */
import { render, screen } from "@testing-library/react"
import { MemoryRouter, Route, Routes, useLocation } from "react-router"
import { describe, expect, it } from "vitest"
import { AuthContext, type AuthState } from "@/stores/auth"
import { RootLayout } from "./RootLayout"

const AUTH: AuthState = {
  mode: "anonymous",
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

function Where() {
  const { pathname, search } = useLocation()
  return <div data-testid="where">{pathname + search}</div>
}

function renderAt(path: string, auth: Partial<AuthState>) {
  return render(
    <AuthContext.Provider value={{ ...AUTH, ...auth }}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route element={<RootLayout />}>
            <Route path="/projects/*" element={<div>page</div>} />
          </Route>
          <Route path="*" element={<Where />} />
        </Routes>
      </MemoryRouter>
    </AuthContext.Provider>,
  )
}

describe("RootLayout", () => {
  it("redirects anonymous users to login with the path to return to", () => {
    renderAt("/projects/A?tab=1", { mode: "anonymous" })
    expect(screen.getByTestId("where")).toHaveTextContent("/login?next=%2Fprojects%2FA%3Ftab%3D1")
  })

  it("redirects to setup when no admin exists", () => {
    renderAt("/projects/A", { mode: "anonymous", setupRequired: true })
    expect(screen.getByTestId("where")).toHaveTextContent("/setup")
  })

  it("offers a retry when the server is unreachable", () => {
    renderAt("/projects/A", { mode: "error" })
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument()
  })
})
