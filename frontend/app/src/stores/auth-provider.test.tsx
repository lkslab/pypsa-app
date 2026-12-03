/**
 * The session gate. Mode is driven by /version's auth capabilities first, then
 * /auth/me: an explicit auth.enabled:false is authenticated with no user, setup pending funnels
 * to /setup, and otherwise /auth/me answers 200 (authenticated) or 401
 * (anonymous). Anything else is "error" rather than a splash that spins forever.
 */
import { screen, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it } from "vitest"
import { authKeys } from "@/lib/api/queries"
import { ME, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { useAuth } from "./auth"

function Probe() {
  const { mode, setupRequired, registrationEnabled, agent, authEnabled, user } = useAuth()
  return (
    <>
      <span data-testid="mode">
        {mode}:{String(setupRequired)}:{String(registrationEnabled)}
      </span>
      <span data-testid="agent">{agent}</span>
      <span data-testid="auth-off">
        {String(authEnabled)}:{String(user)}
      </span>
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

// renderApp supplies the real AuthProvider; each test routes /version/ itself
// (and /auth/me when it differs from the default signed-in answer).
const renderAuth = () => {
  renderApp(<Probe />, { stub: http })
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
  http.route("/api/v1/auth/me", ME)
})

describe("AuthProvider mode", () => {
  it("still reads /auth/me when a stub omits the auth block", async () => {
    http.route("/api/v1/version/", versionWith(null), 200)
    http.route("/api/v1/auth/me", { ...ME, username: "ada" })
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("authenticated:false:false"))
  })

  it("treats disabled auth as authenticated with auth off", async () => {
    http.route(
      "/api/v1/version/",
      versionWith({ enabled: false, registration_enabled: false, setup_required: false }),
      200,
    )
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("authenticated:false:false"))
    expect(screen.getByTestId("auth-off").textContent).toBe("false:null")
  })

  it("never reads /auth/me with auth disabled, even when it would 404", async () => {
    http.route(
      "/api/v1/version/",
      versionWith({ enabled: false, registration_enabled: false, setup_required: false }),
      200,
    )
    http.route("/api/v1/auth/me", { detail: "Not Found" }, 404)
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("authenticated:false:false"))
    expect(http.requests.filter((r) => r.path === "/api/v1/auth/me")).toEqual([])
  })

  it("does not read /auth/me while /version is pending", async () => {
    http.route("/api/v1/version/", () => new Promise(() => {}), 200)
    const mode = renderAuth()
    await waitFor(() => expect(http.requests.some((r) => r.path === "/api/v1/version/")).toBe(true))
    expect(mode()).toBe("loading:false:false")
    expect(http.requests.filter((r) => r.path === "/api/v1/auth/me")).toEqual([])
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

  it("stays authenticated when a background version refetch fails", async () => {
    http.route(
      "/api/v1/version/",
      versionWith({ enabled: true, registration_enabled: false, setup_required: false }),
      200,
    )
    const { client } = renderApp(<Probe />, { stub: http })
    await waitFor(() =>
      expect(screen.getByTestId("mode").textContent).toBe("authenticated:false:false"),
    )

    http.route("/api/v1/version/", { detail: "boom" }, 500)
    await client.invalidateQueries({ queryKey: authKeys.version() })
    await waitFor(() =>
      expect(http.requests.filter((r) => r.path === "/api/v1/version/").length).toBeGreaterThan(1),
    )
    expect(screen.getByTestId("mode").textContent).toBe("authenticated:false:false")
  })

  it("exposes the assistant state from the version payload", async () => {
    http.route("/api/v1/version/", { ...versionWith(null), agent: "unconfigured" }, 200)
    http.route("/api/v1/auth/me", { ...ME, username: "ada" })
    renderAuth()
    await waitFor(() => expect(screen.getByTestId("agent").textContent).toBe("unconfigured"))
  })
})

describe("AuthProvider capabilities", () => {
  const renderCapabilities = () => {
    renderApp(<CapabilitiesProbe />, { stub: http })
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

describe("AuthProvider server capabilities", () => {
  function Flags() {
    const {
      authEnabled,
      localFiles,
      feedbackInbox,
      modelManagement,
      canConfigureModels,
      pixiAvailable,
    } = useAuth()
    return (
      <span data-testid="flags">
        {[
          authEnabled,
          localFiles,
          feedbackInbox,
          modelManagement,
          canConfigureModels,
          pixiAvailable,
        ]
          .map(String)
          .join(":")}
      </span>
    )
  }
  const flags = () => screen.getByTestId("flags").textContent

  it("maps the version payload onto the capability fields", async () => {
    http.route(
      "/api/v1/version/",
      {
        ...versionWith({ enabled: false }),
        local_files: true,
        feedback_inbox: false,
        model_management: "settings_dialog",
        pixi_available: false,
      },
      200,
    )
    renderApp(<Flags />, { stub: http })
    await waitFor(() => expect(flags()).toBe("false:true:false:settings_dialog:true:false"))
  })

  it("carries no capabilities when the payload omits them", async () => {
    http.route("/api/v1/version/", versionWith({ enabled: true, setup_required: false }), 200)
    http.route("/api/v1/auth/me", { ...ME, username: "ada" })
    renderApp(<Flags />, { stub: http })
    await waitFor(() => expect(flags()).toBe("true:false:false:null:false:true"))
  })
})

describe("AuthProvider sharing", () => {
  const renderSharing = () => {
    renderApp(<SharingProbe />, { stub: http })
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
