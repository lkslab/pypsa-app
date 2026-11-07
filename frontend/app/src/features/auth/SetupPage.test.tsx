/** The setup page posts the first admin, then hard-navigates home. */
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
import SetupPage from "./SetupPage"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

afterEach(() => vi.unstubAllGlobals())

function Mode() {
  return <p>mode:{useAuth().mode}</p>
}

const setup = async () => {
  renderApp(
    <>
      <SetupPage />
      <Mode />
    </>,
    {
      stub: http,
      route: "/setup",
      auth: { me: null, version: { auth: { ...VERSION.auth, setup_required: true } } },
    },
  )
  await screen.findByText("mode:anonymous")
}

describe("SetupPage", () => {
  it("posts the first admin and redirects home", async () => {
    const assign = vi.fn()
    vi.stubGlobal("location", { ...window.location, assign })
    http.route("/api/v1/auth/setup", ME)
    await setup()

    await userEvent.type(screen.getByLabelText("Username"), "ada")
    await userEvent.type(screen.getByLabelText("Email"), "ada@example.org")
    await userEvent.type(screen.getByLabelText("Password"), "hunter22")
    await userEvent.click(screen.getByRole("button", { name: "Create admin account" }))

    await waitFor(() => expect(assign).toHaveBeenCalledWith("/"))
    const req = apiRequests(http).find((r) => r.path === "/api/v1/auth/setup")
    expect(req?.method).toBe("POST")
    expect(req?.body).toEqual({ username: "ada", email: "ada@example.org", password: "hunter22" })
    expect(screen.getByRole("button", { name: "Create admin account" })).toBeDisabled()
  })
})
