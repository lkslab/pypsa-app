/**
 * Covers the palette's user-facing contract. Ctrl+K opens it, typing
 * fuzzy-filters the command list, arrows plus Enter run the highlighted
 * command and close the dialog, and a hopeless query shows the empty state.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it } from "vitest"
import { useDialogStore } from "@/stores/dialogs"
import { usePaletteStore } from "@/stores/palette"
import { useTabStore } from "@/stores/tabs"
import { useThemeStore } from "@/stores/theme"
import { EMPTY_CONTENTS, stubFetch, testQueryClient, wrapper } from "@/test/query-harness"
import { CommandPalette } from "./CommandPalette"

const setup = () => {
  const http = stubFetch()
  const Wrapper = wrapper(testQueryClient())
  render(<CommandPalette />, { wrapper: Wrapper })
  return http
}

const projectList = (id: string, role: "owner" | "editor" | "viewer") => ({
  data: [
    {
      id,
      name: "Alpha",
      effective_role: role,
      instance_visible: false,
      is_personal: false,
      via_admin: false,
      path_missing: false,
      name_is_default: false,
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    },
  ],
  meta: { total: 1, offset: 0, limit: 100, count: 1 },
})

const runImportNetwork = async () => {
  const user = userEvent.setup()
  await user.keyboard("{Control>}k{/Control}")
  await user.type(screen.getByPlaceholderText(/type a command/i), "Import network")
  await user.click(await screen.findByRole("option", { name: "Import network" }))
}

beforeEach(() => {
  usePaletteStore.setState({ open: false })
  useThemeStore.setState({ theme: "system", isDark: false })
  useDialogStore.setState({ open: null })
})

afterEach(() => {
  useTabStore.setState({ activeProjectId: null })
})

describe("CommandPalette", () => {
  it("opens on Ctrl+K and closes on a second Ctrl+K", async () => {
    const user = userEvent.setup()
    setup()
    expect(screen.queryByPlaceholderText(/type a command/i)).not.toBeInTheDocument()
    await user.keyboard("{Control>}k{/Control}")
    expect(screen.getByPlaceholderText(/type a command/i)).toBeInTheDocument()
    await user.keyboard("{Control>}k{/Control}")
    await waitFor(() =>
      expect(screen.queryByPlaceholderText(/type a command/i)).not.toBeInTheDocument(),
    )
  })

  it("closes on Escape", async () => {
    const user = userEvent.setup()
    setup()
    await user.keyboard("{Control>}k{/Control}")
    await user.keyboard("{Escape}")
    await waitFor(() =>
      expect(screen.queryByPlaceholderText(/type a command/i)).not.toBeInTheDocument(),
    )
  })

  it("fuzzy-filters commands as the user types", async () => {
    const user = userEvent.setup()
    setup()
    await user.keyboard("{Control>}k{/Control}")
    expect(screen.getByRole("option", { name: "Import network" })).toBeInTheDocument()
    await user.type(screen.getByPlaceholderText(/type a command/i), "thm lgh")
    expect(screen.getByRole("option", { name: "Theme: light" })).toBeInTheDocument()
    expect(screen.queryByRole("option", { name: "Import network" })).not.toBeInTheDocument()
  })

  it("runs the arrow-selected command on Enter and closes", async () => {
    const user = userEvent.setup()
    setup()
    await user.keyboard("{Control>}k{/Control}")
    await user.type(screen.getByPlaceholderText(/type a command/i), "theme:")
    // Equal scores keep declaration order (Light, Dark, System), so one step down is Dark.
    await user.keyboard("{ArrowDown}{Enter}")
    expect(useThemeStore.getState().theme).toBe("dark")
    await waitFor(() =>
      expect(screen.queryByPlaceholderText(/type a command/i)).not.toBeInTheDocument(),
    )
  })

  it("shows the empty state when nothing matches", async () => {
    const user = userEvent.setup()
    setup()
    await user.keyboard("{Control>}k{/Control}")
    await user.type(screen.getByPlaceholderText(/type a command/i), "zzzzqqqq")
    expect(screen.getByText("No results found.")).toBeInTheDocument()
    expect(screen.queryByRole("option")).not.toBeInTheDocument()
  })
})

describe("Import network project scoping", () => {
  it("omits the active project when the caller can only view it, since the upload would only 403", async () => {
    const http = setup()
    http.route("/api/v1/projects/", projectList("p1", "viewer"))
    useTabStore.setState({ activeProjectId: "p1" })

    await runImportNetwork()

    expect(useDialogStore.getState().open).toEqual({ kind: "uploadNetwork", projectId: undefined })
  })

  it("names the active project when the caller can edit it", async () => {
    const http = setup()
    http.route("/api/v1/projects/", projectList("p1", "editor"))
    useTabStore.setState({ activeProjectId: "p1" })

    await runImportNetwork()

    expect(useDialogStore.getState().open).toEqual({ kind: "uploadNetwork", projectId: "p1" })
  })
})

describe("Chat sessions in the palette", () => {
  it("surfaces a session of the active project as an Open chat entry", async () => {
    const http = setup()
    http.route("/api/v1/projects/", projectList("p1", "editor"))
    http.route("/api/v1/projects/p1/contents", { ...EMPTY_CONTENTS, sessions: [{ id: "s1", name: "Grid tweaks" }] })
    useTabStore.setState({ activeProjectId: "p1" })

    const user = userEvent.setup()
    await user.keyboard("{Control>}k{/Control}")
    await user.type(screen.getByPlaceholderText(/type a command/i), "Grid tweaks")

    expect(await screen.findByRole("option", { name: "Grid tweaks" })).toBeInTheDocument()
  })
})
