/**
 * A render throw in a routed page, or a lazy route chunk that fails to load
 * after a deploy, must land on the error surface instead of unmounting the
 * whole tree to a blank document. The project workspace stands in for the first,
 * the admin page's rejected dynamic import for the second.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Suspense } from "react"
import { useNavigate } from "react-router"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { AuthProvider } from "@/stores/auth-provider"
import {
  LIST_META,
  ME,
  stubFetch,
  testQueryClient,
  VERSION,
  wrapper,
  type FetchStub,
} from "@/test/query-harness"
import { AppRoutes } from "./App"
import "@/test/jsdom-shims"

// A page that breaks while rendering.
vi.mock("@/features/workspace/WorkspaceShell", () => ({
  default: function BrokenWorkspaceShell(): never {
    throw new Error("workspace render boom")
  },
}))

// A throwing factory makes the lazy import reject, the stale-chunk failure a
// deploy leaves behind.
vi.mock("@/features/admin/AdminPage", () => {
  throw new Error("Failed to fetch dynamically imported module: /assets/AdminPage-0a1b2c3d.js")
})

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  // React logs caught render errors to console.error. The boundary is doing
  // its job, so silence the noise rather than asserting on it.
  vi.spyOn(console, "error").mockImplementation(() => {})
})

afterEach(() => {
  vi.restoreAllMocks()
})

/** The error surface replaces the whole route table, so back navigation needs a sibling. */
function BackButton() {
  const navigate = useNavigate()
  return <button onClick={() => navigate(-1)}>go back</button>
}

/** Mirrors App(): the route table under a bare Suspense, no boundary outside it. */
const setup = (entries: string[]) => {
  http.route("/api/v1/version/", VERSION)
  http.route("/api/v1/auth/me", ME)
  http.route("/api/v1/projects/", { data: [], meta: LIST_META })

  const Wrapper = wrapper(testQueryClient(), entries)
  return render(
    <Wrapper>
      <AuthProvider>
        <Suspense fallback={null}>
          <AppRoutes />
        </Suspense>
        <BackButton />
      </AuthProvider>
    </Wrapper>,
  )
}

describe("AppRoutes error containment", () => {
  it("shows the error surface instead of a blank page when a routed page throws during render", async () => {
    const { container } = setup(["/projects/p1"])

    expect(
      await screen.findByText(/ran into a problem/i, undefined, { timeout: 5000 }),
    ).toBeInTheDocument()
    expect(container).not.toBeEmptyDOMElement()
  })

  it("offers a reload of the app when a lazy route chunk fails to load", async () => {
    const { container } = setup(["/admin/users"])

    expect(
      await screen.findByText(/the app was updated/i, undefined, { timeout: 5000 }),
    ).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Reload app" })).toBeInTheDocument()
    expect(container).not.toBeEmptyDOMElement()
  })

  it("clears the error surface when navigating back to a healthy route", async () => {
    setup(["/projects", "/projects/p1"])
    await screen.findByText(/ran into a problem/i, undefined, { timeout: 5000 })

    await userEvent.click(screen.getByRole("button", { name: "go back" }))

    await waitFor(
      () => expect(screen.queryByText(/ran into a problem/i)).not.toBeInTheDocument(),
      { timeout: 5000 },
    )
    expect(await screen.findByText(/projects/i, undefined, { timeout: 5000 })).toBeInTheDocument()
  })
})
