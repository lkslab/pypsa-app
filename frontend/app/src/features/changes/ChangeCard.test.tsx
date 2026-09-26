/** ChangeCard renders its summary on the shared `EmbedCard` shell, never as a link. */
import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import type { ChangeCardPart } from "@/lib/api/client"
import { ChangeCard } from "./ChangeCard"

const PART: ChangeCardPart = {
  type: "change-card",
  from_tree: "aaa",
  to_tree: "bbb",
  files: [{ path: "config.yaml", status: "modified", additions: 2, deletions: 1 }],
}

const SHELL_CLASSES = ["rounded-lg", "border", "border-border", "bg-card"]

describe("ChangeCard", () => {
  it("carries the shell classes on its root", () => {
    const { container } = render(<ChangeCard part={PART} />)
    expect(container.firstElementChild).toHaveClass(...SHELL_CLASSES)
  })

  it("renders its summary without a link", () => {
    render(<ChangeCard part={PART} />)
    expect(screen.getByText("config.yaml")).toBeInTheDocument()
    expect(screen.queryByRole("link")).not.toBeInTheDocument()
  })
})
