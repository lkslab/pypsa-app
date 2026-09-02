/** Escape must cancel the edit in place, not bubble to whatever dialog wraps this bar. */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { PathBar } from "./PathBar"

describe("PathBar", () => {
  it("Escape cancels editing without reaching a listener on an ancestor", async () => {
    const onNavigate = vi.fn()
    const onAncestorKeyDown = vi.fn()
    render(
      <div onKeyDown={onAncestorKeyDown}>
        <PathBar path="/home/ada" onNavigate={onNavigate} />
      </div>,
    )

    await userEvent.click(screen.getByTestId("path-trailing"))
    const input = await screen.findByRole("textbox", { name: /path/i })
    await userEvent.type(input, "{Escape}")

    // Back to the breadcrumb, so the edit was cancelled.
    expect(screen.queryByRole("textbox", { name: /path/i })).not.toBeInTheDocument()
    expect(onNavigate).not.toHaveBeenCalled()
    expect(onAncestorKeyDown).not.toHaveBeenCalled()
  })
})
