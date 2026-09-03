/**
 * The login page posts {identifier, password} to /auth/login. A pending account
 * comes back 403 "pending" and must be told inline, not bounced. The register
 * link only exists where the server allows self-service sign-up. The payload
 * shapes here mirror backend/api/routes/auth.py.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import LoginPage from "./LoginPage"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const authState = { mode: "anonymous", setupRequired: false, registrationEnabled: false }
vi.mock("@/stores/auth", () => ({
  useAuth: () => authState,
}))

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  authState.mode = "anonymous"
  authState.setupRequired = false
  authState.registrationEnabled = false
})

const setup = () => {
  const Wrapper = wrapper(testQueryClient())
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
    http.route("/api/v1/auth/login", { detail: "pending" }, 403)
    setup()
    await userEvent.type(screen.getByLabelText("Username or email"), "ada")
    await userEvent.type(screen.getByLabelText("Password"), "hunter2")
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }))

    expect(await screen.findByText(/awaiting approval/i)).toBeInTheDocument()
    expect(screen.getByLabelText("Password")).toBeInTheDocument()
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
})
