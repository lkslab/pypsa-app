/** The dot announces its label and hides the disc from assistive tech. */
import { render, screen } from "@testing-library/react"
import { expect, it } from "vitest"
import { UnseenDot } from "./unseen-dot"

it("renders a labelled status and an aria-hidden disc", () => {
  const { container } = render(<UnseenDot label="New results" />)
  expect(screen.getByRole("status")).toHaveTextContent("New results")
  expect(container.querySelector("[aria-hidden]")).toHaveClass(
    "size-1.5",
    "rounded-full",
    "bg-warning",
  )
})
