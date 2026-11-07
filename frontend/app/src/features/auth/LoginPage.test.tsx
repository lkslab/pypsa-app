/**
 * The login page posts {identifier, password} to /auth/login. A pending account
 * comes back 403 with code `account_pending` and must be told inline, not bounced. The register
 * link only exists where the server allows self-service sign-up. The payload
 * shapes here mirror backend/api/routes/auth.py. SSO is a separate path, a
 * button that hands off to the backend's redirect dance, and a set of inline
 * errors the callback bounces back as `?error=`.
 */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { useAuth } from "@/stores/auth"
import {
  ME,
  VERSION,
  apiRequests,
  renderApp,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import LoginPage from "./LoginPage"

type AuthSettings = {
  registration_enabled?: boolean
  oidc_enabled?: boolean
  oidc_provider_name?: string | null
  password_login_enabled?: boolean
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

afterEach(() => vi.unstubAllGlobals())

/** Reports the resolved auth mode, so a test can wait for the page to see the server's answer. */
function Mode() {
  return <p>mode:{useAuth().mode}</p>
}

/** Anonymous (`/auth/me` answers 401) with the server's auth settings; resolves once the provider has settled. */
const setup = async (settings: AuthSettings = {}, route = "/login") => {
  renderApp(
    <>
      <LoginPage />
      <Mode />
    </>,
    {
      stub: http,
      route,
      auth: { me: null, version: { auth: { ...VERSION.auth, ...settings } } },
    },
  )
  await screen.findByText("mode:anonymous")
}

describe("LoginPage", () => {
  it("renders the identifier and password fields", async () => {
    await setup()
    expect(screen.getByLabelText("Username or email")).toBeInTheDocument()
    expect(screen.getByLabelText("Password")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Sign in" })).toBeInTheDocument()
  })

  it("posts the credentials to /auth/login", async () => {
    http.route("/api/v1/auth/login", ME)
    await setup()
    await userEvent.type(screen.getByLabelText("Username or email"), "ada")
    await userEvent.type(screen.getByLabelText("Password"), "hunter2")
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }))

    await waitFor(() => {
      const req = apiRequests(http).find((r) => r.path === "/api/v1/auth/login")
      expect(req).toBeDefined()
      expect(req?.method).toBe("POST")
      expect(req?.body).toEqual({ identifier: "ada", password: "hunter2" })
    })
  })

  it("tells an unapproved account it is awaiting approval, without leaving the form", async () => {
    http.route(
      "/api/v1/auth/login",
      { detail: "Your account is pending approval", code: "account_pending" },
      403,
    )
    await setup()
    await userEvent.type(screen.getByLabelText("Username or email"), "ada")
    await userEvent.type(screen.getByLabelText("Password"), "hunter2")
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }))

    expect(await screen.findByText(/awaiting approval/i)).toBeInTheDocument()
    expect(screen.getByLabelText("Password")).toBeInTheDocument()
  })

  it("keeps the sign-in button disabled after success, since the page hard-navigates", async () => {
    vi.stubGlobal("location", { ...window.location, assign: vi.fn() })
    http.route("/api/v1/auth/login", ME)
    await setup()
    await userEvent.type(screen.getByLabelText("Username or email"), "ada")
    await userEvent.type(screen.getByLabelText("Password"), "hunter2")
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }))
    await waitFor(() => expect(screen.getByRole("button", { name: "Sign in" })).toBeDisabled())
  })

  it("does not claim awaiting approval for a 403 without the account_pending code", async () => {
    http.route("/api/v1/auth/login", { detail: "pending" }, 403)
    await setup()
    await userEvent.type(screen.getByLabelText("Username or email"), "ada")
    await userEvent.type(screen.getByLabelText("Password"), "hunter2")
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }))

    await waitFor(() =>
      expect(apiRequests(http).some((r) => r.path === "/api/v1/auth/login")).toBe(true),
    )
    expect(screen.queryByText(/awaiting approval/i)).not.toBeInTheDocument()
  })

  it("shows a generic message on bad credentials", async () => {
    http.route("/api/v1/auth/login", { detail: "Invalid credentials" }, 401)
    await setup()
    await userEvent.type(screen.getByLabelText("Username or email"), "ada")
    await userEvent.type(screen.getByLabelText("Password"), "nope")
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }))

    expect(await screen.findByText("Incorrect username or password.")).toBeInTheDocument()
  })

  it("hides the register link when registration is disabled", async () => {
    await setup({ registration_enabled: false })
    expect(screen.queryByRole("link", { name: /sign up/i })).not.toBeInTheDocument()
  })

  it("offers the register link when registration is enabled", async () => {
    await setup({ registration_enabled: true })
    expect(screen.getByRole("link", { name: /sign up/i })).toBeInTheDocument()
  })

  it("hides the SSO button when oidc is off", async () => {
    await setup({ oidc_enabled: false })
    expect(screen.queryByRole("button", { name: /sign in with/i })).not.toBeInTheDocument()
  })

  it("shows the SSO button with the provider name when oidc is on", async () => {
    await setup({ oidc_enabled: true, oidc_provider_name: "Okta" })
    expect(screen.getByRole("button", { name: "Sign in with Okta" })).toBeInTheDocument()
  })

  it("hands off to the backend's oidc login route with the encoded next", async () => {
    const assign = vi.fn()
    vi.stubGlobal("location", { ...window.location, assign })
    await setup({ oidc_enabled: true, oidc_provider_name: "Okta" }, "/login?next=%2Fprojects%2F1")

    await userEvent.click(screen.getByRole("button", { name: "Sign in with Okta" }))

    expect(assign).toHaveBeenCalledWith(
      "/api/v1/auth/oidc/login?next=" + encodeURIComponent("/projects/1"),
    )
  })

  it("hides the password form, forgot-password hint and register link when password login is disabled", async () => {
    await setup({ password_login_enabled: false, oidc_enabled: true, oidc_provider_name: "Okta" })
    expect(screen.queryByLabelText("Username or email")).not.toBeInTheDocument()
    expect(screen.queryByLabelText("Password")).not.toBeInTheDocument()
    expect(screen.queryByText(/forgot your password/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/don't have an account/i)).not.toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Sign in with Okta" })).toBeInTheDocument()
  })

  it.each([
    ["oidc_failed", /sign-in failed/i],
    ["provisioning_disabled", /sign-ups via sso are disabled/i],
    ["email_conflict", /already exists/i],
    ["account_pending", /awaiting approval/i],
    ["account_disabled", /your account is disabled/i],
    ["something_new", /sign-in failed/i],
    ["__proto__", /sign-in failed/i],
  ])("renders the inline error for ?error=%s", async (code, expected) => {
    await setup({}, `/login?error=${code}`)
    expect(await screen.findByText(expected)).toBeInTheDocument()
  })

  it("falls back to the generic message for an unknown code, including inherited Object.prototype names", async () => {
    await setup({}, "/login?error=__proto__")
    expect(await screen.findByText(/sign-in failed/i)).toBeInTheDocument()
  })
})
