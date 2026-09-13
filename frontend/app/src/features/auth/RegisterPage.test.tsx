/**
 * The register page posts {username, email, password} to /auth/register. The
 * auth store boots with mode "loading" and registrationEnabled false before
 * /version resolves, so the page must not read that boot state as "registration
 * is off" and bounce to /login before the real answer arrives.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import RegisterPage from "./RegisterPage"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const authState: {
  mode: "loading" | "error" | "anonymous" | "authenticated" | "single-user"
  setupRequired: boolean
  registrationEnabled: boolean
  version: { auth?: { registration_approval: boolean } } | null
} = {
  mode: "loading",
  setupRequired: false,
  registrationEnabled: false,
  version: null,
}
vi.mock("@/stores/auth", () => ({
  useAuth: () => authState,
}))

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  authState.mode = "loading"
  authState.setupRequired = false
  authState.registrationEnabled = false
  authState.version = null
})

const setup = () => {
  const Wrapper = wrapper(testQueryClient(), ["/register"])
  render(
    <Wrapper>
      <RegisterPage />
    </Wrapper>,
  )
}

describe("RegisterPage", () => {
  it("renders nothing and does not redirect while the auth store is still loading", () => {
    authState.mode = "loading"
    setup()
    expect(screen.queryByRole("heading")).not.toBeInTheDocument()
    expect(screen.queryByLabelText("Username")).not.toBeInTheDocument()
  })

  it("renders nothing and does not redirect when the session is unreachable", () => {
    authState.mode = "error"
    setup()
    expect(screen.queryByRole("heading")).not.toBeInTheDocument()
    expect(screen.queryByLabelText("Username")).not.toBeInTheDocument()
  })

  it("renders the form once loaded, anonymous, with registration enabled", () => {
    authState.mode = "anonymous"
    authState.registrationEnabled = true
    authState.version = { auth: { registration_approval: true } }
    setup()
    expect(screen.getByRole("heading", { name: "Create an account" })).toBeInTheDocument()
    expect(screen.getByLabelText("Username")).toBeInTheDocument()
  })

  it("posts the credentials to /auth/register", async () => {
    authState.mode = "anonymous"
    authState.registrationEnabled = true
    authState.version = { auth: { registration_approval: true } }
    setup()

    await userEvent.type(screen.getByLabelText("Username"), "ada")
    await userEvent.type(screen.getByLabelText("Email"), "ada@example.org")
    await userEvent.type(screen.getByLabelText("Password"), "hunter22")
    await userEvent.click(screen.getByRole("button", { name: "Create account" }))

    const req = http.requests.find((r) => r.path === "/api/v1/auth/register")
    expect(req).toBeDefined()
    expect(req?.method).toBe("POST")
    expect(req?.body).toEqual({ username: "ada", email: "ada@example.org", password: "hunter22" })
  })
})
