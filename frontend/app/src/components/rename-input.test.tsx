/**
 * RenameInput: edit-in-place for a name. Enter and blur both commit, Escape
 * cancels with null, and once one of those fires, nothing after it can fire
 * again (the guard that keeps Enter-then-blur from double-committing).
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { RenameInput } from "./rename-input"

describe("RenameInput", () => {
  it("starts focused with the initial value", () => {
    render(<RenameInput initial="Alpha" label="Project name" onDone={() => {}} />)
    const input = screen.getByRole("textbox", { name: "Project name" }) as HTMLInputElement
    expect(input).toHaveFocus()
    expect(input.value).toBe("Alpha")
  })

  it("commits the typed value on Enter", async () => {
    const onDone = vi.fn()
    render(<RenameInput initial="Alpha" label="Project name" onDone={onDone} />)

    await userEvent.clear(screen.getByRole("textbox", { name: "Project name" }))
    await userEvent.type(screen.getByRole("textbox", { name: "Project name" }), "Beta{Enter}")

    expect(onDone).toHaveBeenCalledExactlyOnceWith("Beta")
  })

  it("cancels with null on Escape, without committing the typed value", async () => {
    const onDone = vi.fn()
    render(<RenameInput initial="Alpha" label="Project name" onDone={onDone} />)

    await userEvent.type(screen.getByRole("textbox", { name: "Project name" }), " extra")
    await userEvent.keyboard("{Escape}")

    expect(onDone).toHaveBeenCalledExactlyOnceWith(null)
  })

  it("commits the current value on blur", async () => {
    const onDone = vi.fn()
    render(
      <>
        <RenameInput initial="Alpha" label="Project name" onDone={onDone} />
        <button type="button">elsewhere</button>
      </>,
    )

    await userEvent.clear(screen.getByRole("textbox", { name: "Project name" }))
    await userEvent.type(screen.getByRole("textbox", { name: "Project name" }), "Gamma")
    await userEvent.click(screen.getByRole("button", { name: "elsewhere" }))

    expect(onDone).toHaveBeenCalledExactlyOnceWith("Gamma")
  })

  it("does not fire onDone twice when Enter is followed by a blur", async () => {
    const onDone = vi.fn()
    render(
      <>
        <RenameInput initial="Alpha" label="Project name" onDone={onDone} />
        <button type="button">elsewhere</button>
      </>,
    )

    await userEvent.type(screen.getByRole("textbox", { name: "Project name" }), "{Enter}")
    await userEvent.click(screen.getByRole("button", { name: "elsewhere" }))

    expect(onDone).toHaveBeenCalledTimes(1)
  })
})
