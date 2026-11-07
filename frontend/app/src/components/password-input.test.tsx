/** The reveal toggle must be reachable by name, not just by shape, so this asserts its aria-label rather than a class or icon. */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { PasswordField, PasswordInput } from "./password-input"
import { isValidPassword } from "./password-rule"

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

describe("PasswordField", () => {
  const field = (value: string, error?: string | null) =>
    render(
      <PasswordField id="pw" label="Password" value={value} onChange={() => {}} error={error} />,
    )

  it("describes the rule, then errors below 8 characters, then shows the given error", () => {
    const { rerender } = field("")
    expect(screen.getByText("At least 8 characters.")).not.toHaveAttribute("role", "alert")
    expect(screen.getByLabelText("Password")).not.toHaveAttribute("aria-invalid", "true")

    rerender(<PasswordField id="pw" label="Password" value="short" onChange={() => {}} />)
    expect(screen.getByRole("alert")).toHaveTextContent("At least 8 characters.")
    expect(screen.getByLabelText("Password")).toHaveAttribute("aria-invalid", "true")

    rerender(
      <PasswordField
        id="pw"
        label="Password"
        value="long enough"
        onChange={() => {}}
        error="Passwords do not match."
      />,
    )
    expect(screen.getByRole("alert")).toHaveTextContent("Passwords do not match.")
    expect(screen.getByLabelText("Password")).toHaveAttribute("aria-invalid", "true")
  })

  it("isValidPassword needs 8 characters", () => {
    expect(isValidPassword("1234567")).toBe(false)
    expect(isValidPassword("12345678")).toBe(true)
  })
})
