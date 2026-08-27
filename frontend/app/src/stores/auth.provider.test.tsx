/**
 * The session gate. Mode is driven by /version's auth capabilities first, then
 * /auth/me: an explicit auth.enabled:false is single-user, setup pending funnels
 * to /setup, and otherwise /auth/me answers 200 (authenticated) or 401
 * (anonymous). Anything else is "error" rather than a splash that spins forever.
 */
import { render, screen, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it } from "vitest"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { AuthProvider, useAuth } from "./auth"

function Probe() {
  const { mode, setupRequired, registrationEnabled } = useAuth()
  return (
    <span data-testid="mode">
      {mode}:{String(setupRequired)}:{String(registrationEnabled)}
    </span>
  )
}

const renderAuth = () => {
  const Wrapper = wrapper(testQueryClient())
  render(
    <Wrapper>
      <AuthProvider>
        <Probe />
      </AuthProvider>
    </Wrapper>,
  )
  return () => screen.getByTestId("mode").textContent
}

const versionWith = (auth: Record<string, boolean> | null) => ({
  version: "test",
  pypsa_version: "0",
  demo_mode: false,
  runs_enabled: false,
  agent_enabled: false,
  agent_models: [],
  ...(auth ? { auth } : {}),
})

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

describe("AuthProvider mode", () => {
  it("still reads /auth/me when a stub omits the auth block", async () => {
    http.route("/api/v1/version/", versionWith(null))
    http.route("/api/v1/auth/me", { username: "ada", role: "user", permissions: [] })
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("authenticated:false:false"))
  })

  it("treats disabled auth as single-user", async () => {
    http.route("/api/v1/version/", versionWith({ enabled: false, registration_enabled: false, setup_required: false }))
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("single-user:false:false"))
  })

  it("flags setup when no admin exists yet", async () => {
    http.route(
      "/api/v1/version/",
      versionWith({ enabled: true, registration_enabled: false, setup_required: true }),
    )
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("anonymous:true:false"))
  })

  it("treats 401 from /auth/me as signed out", async () => {
    http.route(
      "/api/v1/version/",
      versionWith({ enabled: true, registration_enabled: true, setup_required: false }),
    )
    http.route("/api/v1/auth/me", { detail: "unauthorized" }, 401)
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("anonymous:false:true"))
  })

  it("reads the signed-in user", async () => {
    http.route(
      "/api/v1/version/",
      versionWith({ enabled: true, registration_enabled: false, setup_required: false }),
    )
    http.route("/api/v1/auth/me", { username: "ada", role: "user", permissions: [] })
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("authenticated:false:false"))
  })

  it("reports an unreachable server instead of loading forever", async () => {
    http.route(
      "/api/v1/version/",
      versionWith({ enabled: true, registration_enabled: false, setup_required: false }),
    )
    http.route("/api/v1/auth/me", { detail: "boom" }, 500)
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("error:false:false"))
  })
})
