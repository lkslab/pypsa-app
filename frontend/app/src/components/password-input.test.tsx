/**
 * A masked input is only safe if the mask actually holds by default and the
 * reveal toggle is reachable by name, not just by shape — hence the
 * aria-label assertion rather than a class or icon check.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { PasswordInput } from "./password-input"

/** A real <label> ties the field to a name, the same way FieldLabel does in callers. */
function setup(props: Partial<React.ComponentProps<typeof PasswordInput>> = {}) {
  const onChange = vi.fn()
  render(
    <div>
      <label htmlFor="pw">Password</label>
      <PasswordInput id="pw" value="secret" onChange={onChange} {...props} />
    </div>,
  )
  return { onChange, input: screen.getByLabelText("Password") }
}

describe("PasswordInput", () => {
  it("masks by default and reveals on toggle", async () => {
    const user = userEvent.setup()
    const { input } = setup()

    expect(input).toHaveAttribute("type", "password")

    await user.click(screen.getByRole("button"))
    expect(input).toHaveAttribute("type", "text")

    await user.click(screen.getByRole("button"))
    expect(input).toHaveAttribute("type", "password")
  })

  it("toggle button carries an aria-label", () => {
    setup()
    expect(screen.getByRole("button")).toHaveAccessibleName(/show password/i)
  })

  it("reports edits through onChange", async () => {
    const user = userEvent.setup()
    const { onChange, input } = setup({ value: "" })

    await user.type(input, "x")
    expect(onChange).toHaveBeenCalledWith("x")
  })
})
