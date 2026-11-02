/** Toggle forwards `shape` to its variants, so `shape="pill"` rounds fully. */
import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { Toggle } from "./toggle"

describe("Toggle", () => {
  it("applies the pill shape", () => {
    render(<Toggle shape="pill" aria-label="x" />)
    expect(screen.getByLabelText("x")).toHaveClass("rounded-full")
  })
})
