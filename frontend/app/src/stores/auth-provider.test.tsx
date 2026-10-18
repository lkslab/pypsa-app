/**
 * The session gate. Mode is driven by /version's auth capabilities first, then
 * /auth/me: an explicit auth.enabled:false is single-user, setup pending funnels
 * to /setup, and otherwise /auth/me answers 200 (authenticated) or 401
 * (anonymous). Anything else is "error" rather than a splash that spins forever.
 */
import { render, screen, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it } from "vitest"
import { ME, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { useAuth } from "./auth"
import { AuthProvider } from "./auth-provider"

function Probe() {
  const { mode, setupRequired, registrationEnabled, agent } = useAuth()
  return (
    <>
      <span data-testid="mode">
        {mode}:{String(setupRequired)}:{String(registrationEnabled)}
      </span>
      <span data-testid="agent">{agent}</span>
    </>
  )
}

function CapabilitiesProbe() {
  const { passwordLoginEnabled, oidcEnabled, oidcProviderName } = useAuth()
  return (
    <span data-testid="capabilities">
      {String(passwordLoginEnabled)}:{String(oidcEnabled)}:{String(oidcProviderName)}
    </span>
  )
}

function SharingProbe() {
  const { sharing } = useAuth()
  return (
    <span data-testid="sharing">
      {String(sharing.instanceVisible)}:{String(sharing.memberLookup)}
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

// Deliberately partial version bodies: the provider must survive stubs and old
// servers that omit the auth block, so these are routed with an explicit status
// to stay outside the schema check.
const versionWith = (auth: Record<string, boolean> | null) => ({
  version: "test",
  pypsa_version: "0",
  runs_enabled: false,
  agent: "unconfigured",
  agent_models: [],
  ...(auth ? { auth } : {}),
})

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

describe("AuthProvider mode", () => {
  it("still reads /auth/me when a stub omits the auth block", async () => {
    http.route("/api/v1/version/", versionWith(null), 200)
    http.route("/api/v1/auth/me", { ...ME, username: "ada" })
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("authenticated:false:false"))
  })

  it("treats disabled auth as single-user", async () => {
    http.route(
      "/api/v1/version/",
      versionWith({ enabled: false, registration_enabled: false, setup_required: false }),
      200,
    )
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("single-user:false:false"))
  })

  it("flags setup when no admin exists yet", async () => {
    http.route(
      "/api/v1/version/",
      versionWith({ enabled: true, registration_enabled: false, setup_required: true }),
      200,
    )
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("anonymous:true:false"))
  })

  it("treats 401 from /auth/me as signed out", async () => {
    http.route(
      "/api/v1/version/",
      versionWith({ enabled: true, registration_enabled: true, setup_required: false }),
      200,
    )
    http.route("/api/v1/auth/me", { detail: "unauthorized" }, 401)
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("anonymous:false:true"))
  })

  it("reads the signed-in user", async () => {
    http.route(
      "/api/v1/version/",
      versionWith({ enabled: true, registration_enabled: false, setup_required: false }),
      200,
    )
    http.route("/api/v1/auth/me", { ...ME, username: "ada" })
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("authenticated:false:false"))
  })

  it("reports an unreachable server instead of loading forever", async () => {
    http.route(
      "/api/v1/version/",
      versionWith({ enabled: true, registration_enabled: false, setup_required: false }),
      200,
    )
    http.route("/api/v1/auth/me", { detail: "boom" }, 500)
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("error:false:false"))
  })

  it("exposes the assistant state from the version payload", async () => {
    http.route(
      "/api/v1/version/",
      { ...versionWith(null), agent: "unconfigured" },
      200,
    )
    http.route("/api/v1/auth/me", { ...ME, username: "ada" })
    renderAuth()
    await waitFor(() => expect(screen.getByTestId("agent").textContent).toBe("unconfigured"))
  })
})

describe("AuthProvider capabilities", () => {
  const renderCapabilities = () => {
    const Wrapper = wrapper(testQueryClient())
    render(
      <Wrapper>
        <AuthProvider>
          <CapabilitiesProbe />
        </AuthProvider>
      </Wrapper>,
    )
    return () => screen.getByTestId("capabilities").textContent
  }

  it("derives password login, oidc and the provider name from the version payload", async () => {
    http.route(
      "/api/v1/version/",
      {
        version: "test",
        pypsa_version: "0",
        runs_enabled: false,
        agent_enabled: false,
        agent_models: [],
        auth: {
          enabled: true,
          registration_enabled: false,
          setup_required: false,
          password_login_enabled: false,
          oidc_enabled: true,
          oidc_provider_name: "Okta",
        },
      },
      200,
    )
    const capabilities = renderCapabilities()
    await waitFor(() => expect(capabilities()).toBe("false:true:Okta"))
  })

  it("defaults password login on and oidc off when the auth block is absent", async () => {
    http.route("/api/v1/version/", versionWith(null), 200)
    http.route("/api/v1/auth/me", { ...ME, username: "ada" })
    const capabilities = renderCapabilities()
    await waitFor(() => expect(capabilities()).toBe("true:false:null"))
  })
})

describe("AuthProvider sharing", () => {
  const renderSharing = () => {
    const Wrapper = wrapper(testQueryClient())
    render(
      <Wrapper>
        <AuthProvider>
          <SharingProbe />
        </AuthProvider>
      </Wrapper>,
    )
    return () => screen.getByTestId("sharing").textContent
  }

  it("reads both flags from version.sharing", async () => {
    http.route(
      "/api/v1/version/",
      { ...versionWith(null), sharing: { instance_visible: true, member_lookup: false } },
      200,
    )
    http.route("/api/v1/auth/me", { ...ME, username: "ada" })
    const sharing = renderSharing()
    await waitFor(() => expect(sharing()).toBe("true:false"))
  })

  it("defaults both flags false when the sharing block is absent", async () => {
    http.route("/api/v1/version/", versionWith(null), 200)
    http.route("/api/v1/auth/me", { ...ME, username: "ada" })
    const sharing = renderSharing()
    await waitFor(() => expect(sharing()).toBe("false:false"))
  })
})
