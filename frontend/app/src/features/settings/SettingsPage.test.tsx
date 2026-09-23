/**
 * Where the assistant model panel is (and is not) reachable. Local mode
 * mounts it right here in Settings, server mode reaches it only through
 * Admin > Models instead. AgentModelsPanel's own behaviour is exercised in
 * its own test file.
 */
import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { AuthProvider } from "@/stores/auth-provider"
import { stubFetch, testQueryClient, VERSION, wrapper, type FetchStub } from "@/test/query-harness"
import SettingsPage from "./SettingsPage"

let http: FetchStub

function renderSettings(version: typeof VERSION) {
  http = stubFetch()
  http.route("/api/v1/version/", version)
  const Wrapper = wrapper(testQueryClient(), ["/settings"])
  render(
    <Wrapper>
      <AuthProvider>
        <SettingsPage />
      </AuthProvider>
    </Wrapper>,
  )
}

describe("SettingsPage", () => {
  it("shows the assistant model panel in local mode", async () => {
    renderSettings({ ...VERSION, mode: "local", auth: { ...VERSION.auth, enabled: false } })
    expect(await screen.findByText("Assistant model")).toBeInTheDocument()
    expect(screen.getByLabelText("Base URL")).toBeInTheDocument()
  })

  it("stays hidden in server mode", async () => {
    // auth off (single-user) keeps the /auth/me probe from firing, so only version loads.
    renderSettings({ ...VERSION, auth: { ...VERSION.auth, enabled: false } })
    // About is the last card and always renders, so once it is here the page is settled.
    await screen.findByText("About")
    expect(screen.queryByText("Assistant model")).not.toBeInTheDocument()
  })
})
