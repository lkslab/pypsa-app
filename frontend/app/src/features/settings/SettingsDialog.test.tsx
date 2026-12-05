/** The Settings dialog as AppDialogs mounts it, its sections per mode, the section it opens at, and dismissal. */
import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import type { ReactNode } from "react"
import { beforeEach, describe, expect, it } from "vitest"
import { AppDialogs } from "@/shell"
import { useAuth } from "@/stores/auth"
import { openSettings, useDialogStore } from "@/stores/dialogs"
import { renderApp, stubFetch, VERSION, type FetchStub } from "@/test/query-harness"
import { useLastSettingsSection } from "./sections"
import "@/test/jsdom-shims"

const LOCAL = {
  ...VERSION,
  model_management: "settings_dialog" as const,
  auth: { ...VERSION.auth, enabled: false },
}
const SERVER_AUTH = VERSION
const SERVER_NO_AUTH = {
  ...VERSION,
  auth: { ...VERSION.auth, enabled: false },
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  useDialogStore.setState({ open: null })
  useLastSettingsSection.setState({ last: null })
})

/** Mounts the dialogs only once auth settles, as the shell does. */
function Ready({ children }: { children: ReactNode }) {
  const { mode } = useAuth()
  if (mode === "loading") return null
  return <div data-testid="ready">{children}</div>
}

async function setup(version: typeof VERSION) {
  http.route("/api/v1/settings/instance", { categories: [], fields: [] })
  http.route("/api/v1/settings/agent-models", { error: null, bootstrap_refusal: null, models: [] })
  http.route("/api/v1/me/wallet", { currency: "EUR", gating: false })
  http.route("/api/v1/me/usage", {
    currency: "EUR",
    month: "2026-12",
    first_month: null,
    priced: true,
    total: 0,
    daily: [],
    meters: [],
    projects: [],
  })
  renderApp(
    <Ready>
      <AppDialogs />
    </Ready>,
    { stub: http, auth: { version } },
  )
  await screen.findByTestId("ready")
}

async function open(section?: Parameters<typeof openSettings>[0]) {
  act(() => openSettings(section))
  return screen.findByRole("dialog", { name: "Settings" })
}

const sectionLabels = (dialog: HTMLElement) =>
  within(within(dialog).getByRole("navigation", { name: "Settings sections" }))
    .getAllByRole("button")
    .map((b) => b.textContent)

const currentSection = (dialog: HTMLElement) =>
  within(dialog).getByRole("button", { current: "page" }).textContent

describe("SettingsDialog sections", () => {
  it("lists the Instance section only for settings_dialog", async () => {
    await setup({ ...LOCAL, instance_settings: "settings_dialog" as const })
    expect(sectionLabels(await open())).toEqual([
      "General",
      "Instance",
      "Assistant model",
      "Usage",
      "About",
    ])
  })

  it("omits Instance when the capability is admin_page", async () => {
    await setup({ ...LOCAL, instance_settings: "admin_page" as const })
    expect(sectionLabels(await open())).not.toContain("Instance")
  })

  it("lists General, Assistant model, Usage and About without auth", async () => {
    await setup(LOCAL)
    expect(sectionLabels(await open())).toEqual(["General", "Assistant model", "Usage", "About"])
  })

  it("lists General, Account, Usage and About in server mode with auth on", async () => {
    await setup(SERVER_AUTH)
    expect(sectionLabels(await open())).toEqual(["General", "Account", "Usage", "About"])
  })

  it("lists General, Usage and About in server mode with auth off", async () => {
    await setup(SERVER_NO_AUTH)
    expect(sectionLabels(await open())).toEqual(["General", "Usage", "About"])
  })

  // The gates follow the capabilities, not the deployment mode.
  it("lists Assistant model and Account on a server that manages models in the dialog", async () => {
    await setup({ ...SERVER_AUTH, model_management: "settings_dialog" })
    expect(sectionLabels(await open())).toEqual([
      "General",
      "Assistant model",
      "Account",
      "Usage",
      "About",
    ])
  })

  it("omits Assistant model in local mode when the user may not manage models", async () => {
    await setup({ ...LOCAL, mode: "local", model_management: null })
    expect(sectionLabels(await open())).toEqual(["General", "Usage", "About"])
  })

  it("omits Assistant model when models are managed on the admin page", async () => {
    await setup({ ...SERVER_AUTH, model_management: "admin_page" })
    expect(sectionLabels(await open())).toEqual(["General", "Account", "Usage", "About"])
  })

  it("swaps the pane to the assistant model panel when models are managed in the dialog", async () => {
    await setup(LOCAL)
    const dialog = await open()
    expect(within(dialog).getByRole("group", { name: "Theme" })).toBeInTheDocument()
    await userEvent.click(within(dialog).getByRole("button", { name: "Assistant model" }))
    expect(await within(dialog).findByLabelText("Base URL")).toBeInTheDocument()
    expect(within(dialog).queryByRole("group", { name: "Theme" })).toBeNull()
  })

  it("swaps the pane to the change-password form", async () => {
    await setup(SERVER_AUTH)
    const dialog = await open()
    await userEvent.click(within(dialog).getByRole("button", { name: "Account" }))
    expect(within(dialog).getByLabelText("Current password")).toBeInTheDocument()
    expect(within(dialog).getByLabelText("Confirm new password")).toBeInTheDocument()
  })

  it("never offers the assistant model panel without the settings-dialog capability", async () => {
    await setup(SERVER_NO_AUTH)
    const dialog = await open()
    expect(within(dialog).queryByRole("button", { name: "Assistant model" })).toBeNull()
    expect(within(dialog).queryByLabelText("Base URL")).toBeNull()
  })
})

describe("SettingsDialog usage section", () => {
  it('opens on Usage for openSettings("usage")', async () => {
    await setup(SERVER_AUTH)
    const dialog = await open("usage")
    expect(currentSection(dialog)).toBe("Usage")
    expect(await within(dialog).findByText("No usage in this month.")).toBeInTheDocument()
  })
})

describe("SettingsDialog account section", () => {
  it("flags a short non-matching confirmation as a mismatch, not a length problem", async () => {
    await setup(SERVER_AUTH)
    const dialog = await open()
    await userEvent.click(within(dialog).getByRole("button", { name: "Account" }))
    await userEvent.type(within(dialog).getByLabelText("New password"), "new-password-1")
    const confirm = within(dialog).getByLabelText("Confirm new password")
    await userEvent.type(confirm, "abc")
    expect(within(dialog).getByText("Passwords do not match.")).toBeInTheDocument()
    expect(confirm).toHaveAttribute("aria-invalid", "true")
    expect(confirm.closest("[data-slot=field]")).not.toHaveTextContent("At least 8 characters.")
  })

  it("confirms a password change inline, staying open, and clears it on the next edit", async () => {
    await setup(SERVER_AUTH)
    http.route("/api/v1/auth/password", () => new Response(null, { status: 204 }))
    const dialog = await open("account")
    await userEvent.type(within(dialog).getByLabelText("Current password"), "old-password")
    await userEvent.type(within(dialog).getByLabelText("New password"), "new-password-1")
    await userEvent.type(within(dialog).getByLabelText("Confirm new password"), "new-password-1")
    await userEvent.click(within(dialog).getByRole("button", { name: "Change password" }))

    expect(await within(dialog).findByRole("status")).toHaveTextContent("Password changed.")
    expect(screen.getByRole("dialog", { name: "Settings" })).toBeInTheDocument()
    await userEvent.type(within(dialog).getByLabelText("Current password"), "x")
    expect(within(dialog).queryByRole("status")).toBeNull()
  })
})

describe("SettingsDialog opening section", () => {
  it("opens at General the first time", async () => {
    await setup(LOCAL)
    expect(currentSection(await open())).toBe("General")
  })

  it("reopens at the last section used", async () => {
    await setup(LOCAL)
    const dialog = await open()
    await userEvent.click(within(dialog).getByRole("button", { name: "About" }))
    await userEvent.keyboard("{Escape}")
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())

    expect(currentSection(await open())).toBe("About")
  })

  it("opens at an explicit section over the last one", async () => {
    await setup(LOCAL)
    useLastSettingsSection.setState({ last: "about" })
    const dialog = await open("assistant-model")
    expect(currentSection(dialog)).toBe("Assistant model")
    expect(await within(dialog).findByLabelText("Base URL")).toBeInTheDocument()
  })

  it("falls back to General for a section this mode doesn't offer", async () => {
    await setup(SERVER_AUTH)
    useLastSettingsSection.setState({ last: "about" })
    expect(currentSection(await open("assistant-model"))).toBe("General")
  })
})

describe("SettingsDialog dismissal", () => {
  it("closes on Esc", async () => {
    await setup(SERVER_AUTH)
    await open()
    await userEvent.keyboard("{Escape}")
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
    expect(useDialogStore.getState().open).toBeNull()
  })
})
