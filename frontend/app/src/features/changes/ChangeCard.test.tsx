/** ChangeCard's outer shell is the shared `EmbedCard`, whether it renders plain
 * or as a link to the Changes tab. */
import { render } from "@testing-library/react"
import { MemoryRouter } from "react-router"
import { describe, expect, it } from "vitest"
import type { ChangeCardPart } from "@/lib/api/client"
import { useTabStore } from "@/stores/tabs"
import { ChangeCard } from "./ChangeCard"

const PART: ChangeCardPart = {
  type: "change-card",
  from_tree: "aaa",
  to_tree: "bbb",
  files: [{ path: "config.yaml", status: "modified", additions: 2, deletions: 1 }],
}

const SHELL_CLASSES = ["rounded-lg", "border", "border-border", "bg-card"]

describe("ChangeCard", () => {
  it("carries the shell classes on its root without an active project", () => {
    useTabStore.setState({ activeProjectId: null })
    const { container } = render(<ChangeCard part={PART} />)
    expect(container.querySelector("div > div > div")).toHaveClass(...SHELL_CLASSES)
  })

  it("carries the shell classes on its root when linking to the Changes tab", () => {
    useTabStore.setState({ activeProjectId: "11111111-1111-1111-1111-111111111111" })
    const { container } = render(
      <MemoryRouter>
        <ChangeCard part={PART} />
      </MemoryRouter>,
    )
    expect(container.querySelector("a > div")).toHaveClass(...SHELL_CLASSES)
  })
})
