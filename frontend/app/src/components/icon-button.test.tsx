/**
 * An icon-only button says nothing on its own, so the label has to reach both
 * the accessibility tree and the pointer. What matters here is that one prop
 * does both, that the click still lands, and that a bound shortcut shows up as
 * a real <kbd> rather than plain text.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Search } from "lucide-react"
import { describe, expect, it, vi } from "vitest"
import { TooltipProvider } from "@/components/ui/tooltip"
import { IconButton } from "./icon-button"

const setup = (ui: React.ReactElement) => render(<TooltipProvider>{ui}</TooltipProvider>)

/** The popup is portalled out of the render container, so go through the document. */
const tooltip = () => document.querySelector('[data-slot="tooltip-content"]')

const hover = async (name: string) => {
  await userEvent.hover(screen.getByRole("button", { name }))
  await waitFor(() => expect(tooltip()).not.toBeNull())
  return tooltip()!
}

describe("IconButton", () => {
  it("names the button after its label", () => {
    setup(
      <IconButton label="Search commands">
        <Search />
      </IconButton>,
    )
    expect(screen.getByRole("button", { name: "Search commands" })).toBeInTheDocument()
    expect(tooltip()).toBeNull()
  })

  it("shows the label on hover", async () => {
    setup(
      <IconButton label="Search commands">
        <Search />
      </IconButton>,
    )
    expect(await hover("Search commands")).toHaveTextContent("Search commands")
  })

  it("renders a bound shortcut as a kbd inside the tooltip", async () => {
    setup(
      <IconButton label="Search commands" shortcut="⌘K">
        <Search />
      </IconButton>,
    )
    expect((await hover("Search commands")).querySelector("kbd")).toHaveTextContent("⌘K")
  })

  it("leaves the tooltip free of a kbd when nothing is bound", async () => {
    setup(
      <IconButton label="Search commands">
        <Search />
      </IconButton>,
    )
    expect((await hover("Search commands")).querySelector("kbd")).toBeNull()
  })

  it("passes the click and the button props through", async () => {
    const onClick = vi.fn()
    setup(
      <IconButton label="Dismiss" onClick={onClick} aria-pressed>
        <Search />
      </IconButton>,
    )
    const button = screen.getByRole("button", { name: "Dismiss" })
    expect(button).toHaveAttribute("aria-pressed", "true")
    await userEvent.click(button)
    expect(onClick).toHaveBeenCalledOnce()
  })
})
