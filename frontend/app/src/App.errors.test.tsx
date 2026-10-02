/**
 * A render throw in a routed page, or a lazy route chunk that fails to load
 * after a deploy, must land on the error surface instead of unmounting the
 * whole tree to a blank document. The settings page stands in for the first,
 * the admin page's rejected dynamic import for the second.
 */
import { render, screen } from "@testing-library/react"
import { Suspense } from "react"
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

// A page that breaks while rendering.
vi.mock("@/features/settings/SettingsPage", () => ({
  default: function BrokenSettingsPage(): never {
    throw new Error("settings render boom")
  },
}))

// A route chunk whose hash no longer exists after a deploy: the dynamic
// import itself rejects. A throwing factory makes the import reject.
vi.mock("@/features/admin/AdminPage", () => {
  throw new Error("Failed to fetch dynamically imported module: /assets/AdminPage-0a1b2c3d.js")
})

// The shell scrolls inside a Base UI scroll area, which asks its viewport for
// running animations on a timer. jsdom has no Web Animations.
Element.prototype.getAnimations ??= () => []

// The shell can open an EventSource, which jsdom does not implement.
vi.stubGlobal(
  "EventSource",
  class {
    close() {}
    addEventListener() {}
    removeEventListener() {}
  },
)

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

/** Mirrors App(): the route table under a bare Suspense, no boundary outside it. */
const setup = (path: string) => {
  http.route("/api/v1/version/", VERSION)
  http.route("/api/v1/auth/me", ME)
  http.route("/api/v1/projects/", { data: [], meta: LIST_META })

  const Wrapper = wrapper(testQueryClient(), [path])
  return render(
    <Wrapper>
      <AuthProvider>
        <Suspense fallback={null}>
          <AppRoutes />
        </Suspense>
      </AuthProvider>
    </Wrapper>,
  )
}

describe("AppRoutes error containment", () => {
  it("shows the error surface instead of a blank page when a routed page throws during render", async () => {
    const { container } = setup("/settings")

    expect(
      await screen.findByText(/could not be displayed/i, undefined, { timeout: 5000 }),
    ).toBeInTheDocument()
    expect(container).not.toBeEmptyDOMElement()
  })

  it("shows the error surface when a lazy route chunk fails to load", async () => {
    const { container } = setup("/admin/users")

    expect(
      await screen.findByText(/could not be displayed/i, undefined, { timeout: 5000 }),
    ).toBeInTheDocument()
    expect(container).not.toBeEmptyDOMElement()
  })
})
