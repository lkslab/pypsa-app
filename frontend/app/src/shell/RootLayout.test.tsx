/** The auth gate: anonymous users go to login, a fresh install to setup. */
import { screen } from "@testing-library/react"
import { Route, Routes, useLocation } from "react-router"
import { describe, expect, it } from "vitest"
import { VERSION, renderApp, routeAuth, stubFetch } from "@/test/query-harness"
import { RootLayout } from "./RootLayout"

function Where() {
  const { pathname, search } = useLocation()
  return <div data-testid="where">{pathname + search}</div>
}

function tree() {
  return (
    <Routes>
      <Route element={<RootLayout />}>
        <Route path="/projects/*" element={<div>page</div>} />
      </Route>
      <Route path="*" element={<Where />} />
    </Routes>
  )
}

describe("RootLayout", () => {
  it("redirects anonymous users to login with the path to return to", async () => {
    renderApp(tree(), { route: "/projects/A?tab=1", auth: { me: null } })
    expect(await screen.findByTestId("where")).toHaveTextContent(
      "/login?next=%2Fprojects%2FA%3Ftab%3D1",
    )
  })

  it("redirects to setup when no admin exists", async () => {
    renderApp(tree(), {
      route: "/projects/A",
      auth: { version: { auth: { ...VERSION.auth, setup_required: true } }, me: null },
    })
    expect(await screen.findByTestId("where")).toHaveTextContent("/setup")
  })

  it("offers a retry when the server is unreachable", async () => {
    const stub = stubFetch()
    routeAuth(stub)
    stub.route("/api/v1/auth/me", { detail: "boom" }, 500)
    renderApp(tree(), { route: "/projects/A", stub })
    expect(await screen.findByRole("button", { name: "Try again" })).toBeInTheDocument()
  })
})
