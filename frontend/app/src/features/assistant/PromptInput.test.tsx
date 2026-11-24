import { render, screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { PromptInput } from "./PromptInput"

function renderInput(props: { allowEmpty?: boolean } = {}) {
  render(
    <PromptInput
      onSubmit={vi.fn()}
      status="ready"
      onStop={vi.fn()}
      value=""
      onChange={vi.fn()}
      {...props}
    />,
  )
}

describe("PromptInput", () => {
  it("disables Send on empty text by default", () => {
    renderInput()
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled()
  })

  it("enables Send on empty text with allowEmpty", () => {
    renderInput({ allowEmpty: true })
    expect(screen.getByRole("button", { name: "Send" })).toBeEnabled()
  })
})
