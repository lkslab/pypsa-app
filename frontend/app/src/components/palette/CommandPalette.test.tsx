/**
 * Covers the palette's user-facing contract. Ctrl+K opens it, typing
 * fuzzy-filters the command list, arrows plus Enter run the highlighted
 * command and close the dialog, and a hopeless query shows the empty state.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import { usePaletteStore } from "@/stores/palette"
import { useThemeStore } from "@/stores/theme"
import { stubFetch, testQueryClient, wrapper } from "@/test/query-harness"
import { CommandPalette } from "./CommandPalette"

const setup = () => {
  stubFetch()
  const Wrapper = wrapper(testQueryClient())
  render(<CommandPalette />, { wrapper: Wrapper })
}

beforeEach(() => {
  usePaletteStore.setState({ open: false })
  useThemeStore.setState({ theme: "system", isDark: false })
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
    expect(screen.getByRole("option", { name: "Networks" })).toBeInTheDocument()
    await user.type(screen.getByPlaceholderText(/type a command/i), "thm lgh")
    expect(screen.getByRole("option", { name: "Theme: light" })).toBeInTheDocument()
    expect(screen.queryByRole("option", { name: "Networks" })).not.toBeInTheDocument()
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
