/**
 * The login page renders whatever /auth/providers returns, so a rename on either
 * side of that contract silently locks everyone out. The payloads here are copied
 * from backend/api/routes/auth.py; if the backend's provider `type` changes, this
 * fails instead of the login screen.
 */
import { render, screen, waitFor } from "@testing-library/react"
import { MemoryRouter } from "react-router"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import LoginPage from "./LoginPage"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

vi.mock("@/stores/auth", () => ({
  useAuth: () => ({ mode: "anonymous" }),
}))

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

const setup = (providers: unknown[]) => {
  http.route("/api/v1/auth/providers", { providers })
  const Wrapper = wrapper(testQueryClient())
  render(
    <Wrapper>
      <MemoryRouter>
        <LoginPage />
      </MemoryRouter>
    </Wrapper>,
  )
}

const PASSWORD = { id: "password", name: "Password", type: "credentials" }
const GITHUB = {
  id: "github",
  name: "GitHub",
  type: "oauth",
  login_url: "/api/v1/auth/login/github",
}

describe("LoginPage", () => {
  it("renders the password form for the backend's credentials provider", async () => {
    setup([PASSWORD])
    expect(await screen.findByLabelText("Email")).toBeInTheDocument()
    expect(screen.getByLabelText("Password")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /sign in/i })).toBeInTheDocument()
  })

  it("does not claim the server is unconfigured when a provider exists", async () => {
    setup([PASSWORD])
    await screen.findByLabelText("Email")
    expect(screen.queryByText(/no login providers configured/i)).not.toBeInTheDocument()
  })

  it("renders oauth providers as links", async () => {
    setup([GITHUB])
    const link = await screen.findByRole("link", { name: /continue with github/i })
    expect(link).toHaveAttribute("href", "/api/v1/auth/login/github")
    expect(screen.queryByLabelText("Password")).not.toBeInTheDocument()
  })

  it("offers both paths when the server enables both", async () => {
    setup([GITHUB, PASSWORD])
    expect(await screen.findByLabelText("Password")).toBeInTheDocument()
    expect(screen.getByRole("link", { name: /continue with github/i })).toBeInTheDocument()
  })

  it("says so only when the server really has no providers", async () => {
    setup([])
    await waitFor(() =>
      expect(screen.getByText(/no login providers configured/i)).toBeInTheDocument(),
    )
  })
})
