/**
 * The login page posts {identifier, password} to /auth/login. A pending account
 * comes back 403 with code `account_pending` and must be told inline, not bounced. The register
 * link only exists where the server allows self-service sign-up. The payload
 * shapes here mirror backend/api/routes/auth.py. SSO is a separate path, a
 * button that hands off to the backend's redirect dance, and a set of inline
 * errors the callback bounces back as `?error=`.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import LoginPage from "./LoginPage"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const authState = {
  mode: "anonymous",
  setupRequired: false,
  registrationEnabled: false,
  passwordLoginEnabled: true,
  oidcEnabled: false,
  oidcProviderName: null as string | null,
}
vi.mock("@/stores/auth", () => ({
  useAuth: () => authState,
}))

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  authState.mode = "anonymous"
  authState.setupRequired = false
  authState.registrationEnabled = false
  authState.passwordLoginEnabled = true
  authState.oidcEnabled = false
  authState.oidcProviderName = null
})

afterEach(() => vi.unstubAllGlobals())

const setup = (initialEntries?: string[]) => {
  const Wrapper = wrapper(testQueryClient(), initialEntries)
  render(
    <Wrapper>
      <LoginPage />
    </Wrapper>,
  )
}

describe("LoginPage", () => {
  it("renders the identifier and password fields", () => {
    setup()
    expect(screen.getByLabelText("Username or email")).toBeInTheDocument()
    expect(screen.getByLabelText("Password")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Sign in" })).toBeInTheDocument()
  })

  it("posts the credentials to /auth/login", async () => {
    setup()
    await userEvent.type(screen.getByLabelText("Username or email"), "ada")
    await userEvent.type(screen.getByLabelText("Password"), "hunter2")
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }))

    await waitFor(() => {
      const req = http.requests.find((r) => r.path === "/api/v1/auth/login")
      expect(req).toBeDefined()
      expect(req?.method).toBe("POST")
      expect(req?.body).toEqual({ identifier: "ada", password: "hunter2" })
    })
  })

  it("tells an unapproved account it is awaiting approval, without leaving the form", async () => {
    http.route("/api/v1/auth/login", { detail: "Your account is pending approval", code: "account_pending" }, 403)
    setup()
    await userEvent.type(screen.getByLabelText("Username or email"), "ada")
    await userEvent.type(screen.getByLabelText("Password"), "hunter2")
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }))

    expect(await screen.findByText(/awaiting approval/i)).toBeInTheDocument()
    expect(screen.getByLabelText("Password")).toBeInTheDocument()
  })

  it("does not claim awaiting approval for a 403 without the account_pending code", async () => {
    http.route("/api/v1/auth/login", { detail: "pending" }, 403)
    setup()
    await userEvent.type(screen.getByLabelText("Username or email"), "ada")
    await userEvent.type(screen.getByLabelText("Password"), "hunter2")
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }))

    await waitFor(() => expect(http.requests.some((r) => r.path === "/api/v1/auth/login")).toBe(true))
    expect(screen.queryByText(/awaiting approval/i)).not.toBeInTheDocument()
  })

  it("shows a generic message on bad credentials", async () => {
    http.route("/api/v1/auth/login", { detail: "Invalid credentials" }, 401)
    setup()
    await userEvent.type(screen.getByLabelText("Username or email"), "ada")
    await userEvent.type(screen.getByLabelText("Password"), "nope")
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }))

    expect(await screen.findByText(/incorrect username or password/i)).toBeInTheDocument()
  })

  it("hides the register link when registration is disabled", () => {
    authState.registrationEnabled = false
    setup()
    expect(screen.queryByRole("link", { name: /sign up/i })).not.toBeInTheDocument()
  })

  it("offers the register link when registration is enabled", () => {
    authState.registrationEnabled = true
    setup()
    expect(screen.getByRole("link", { name: /sign up/i })).toBeInTheDocument()
  })

  it("hides the SSO button when oidc is off", () => {
    authState.oidcEnabled = false
    setup()
    expect(screen.queryByRole("button", { name: /sign in with/i })).not.toBeInTheDocument()
  })

  it("shows the SSO button with the provider name when oidc is on", () => {
    authState.oidcEnabled = true
    authState.oidcProviderName = "Okta"
    setup()
    expect(screen.getByRole("button", { name: "Sign in with Okta" })).toBeInTheDocument()
  })

  it("hands off to the backend's oidc login route with the encoded next", async () => {
    authState.oidcEnabled = true
    authState.oidcProviderName = "Okta"
    const assign = vi.fn()
    vi.stubGlobal("location", { ...window.location, assign })
    setup(["/login?next=%2Fprojects%2F1"])

    await userEvent.click(screen.getByRole("button", { name: "Sign in with Okta" }))

    expect(assign).toHaveBeenCalledWith(
      "/api/v1/auth/oidc/login?next=" + encodeURIComponent("/projects/1"),
    )
  })

  it("hides the password form, forgot-password hint and register link when password login is disabled", () => {
    authState.passwordLoginEnabled = false
    authState.oidcEnabled = true
    authState.oidcProviderName = "Okta"
    setup()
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
    setup([`/login?error=${code}`])
    expect(await screen.findByText(expected)).toBeInTheDocument()
  })

  it("falls back to the generic message for an unknown code, including inherited Object.prototype names", async () => {
    setup(["/login?error=__proto__"])
    expect(await screen.findByText(/sign-in failed/i)).toBeInTheDocument()
  })
})
