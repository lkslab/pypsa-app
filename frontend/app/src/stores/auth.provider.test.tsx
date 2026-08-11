/**
 * The session gate. /auth/me answers 400 (auth off) and 401 (signed out); every
 * other outcome used to leave the shell on its loading splash forever, which is
 * invisible to tsc and to any test of the pure capability helpers.
 */
import { render, screen, waitFor } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { stubFetch, testQueryClient, wrapper } from "@/test/query-harness"
import { AuthProvider, useAuth } from "./auth"

function Probe() {
  return <span data-testid="mode">{useAuth().mode}</span>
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

describe("AuthProvider mode", () => {
  it("reports an unreachable server instead of loading forever", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/auth/me", { detail: "boom" }, 500)
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("error"))
  })

  it("treats 401 as signed out", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/auth/me", { detail: "unauthorized" }, 401)
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("anonymous"))
  })

  it("treats 400 as auth being switched off", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/auth/me", { detail: "auth disabled" }, 400)
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("single-user"))
  })

  it("reads the signed-in user", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/auth/me", { username: "ada", role: "user", permissions: [] })
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("authenticated"))
  })
})
