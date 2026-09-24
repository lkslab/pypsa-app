/** The pill shape is its own axis, so it has to win over every size's corner radius. */
import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { Button } from "./button"

describe("Button shape", () => {
  it.each(["icon-sm", "xs"] as const)("pill replaces the %s radius", (size) => {
    render(
      <Button size={size} shape="pill">
        go
      </Button>,
    )
    const button = screen.getByRole("button", { name: "go" })
    expect(button).toHaveClass("rounded-full")
    expect(button.className).not.toMatch(/(^|\s)rounded-(\[|md|lg)/)
  })
})
