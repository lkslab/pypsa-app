/**
 * The one persistent top row for every entity detail view. These tests pin the
 * identity content, the right-aligned actions cluster, its absence when unset,
 * and the className merge.
 */
import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { IdentityBar } from "./IdentityBar"

describe("IdentityBar", () => {
  it("renders children", () => {
    render(<IdentityBar>Network title</IdentityBar>)
    expect(screen.getByText("Network title")).toBeInTheDocument()
  })

  it("renders actions inside a right-aligned container", () => {
    render(<IdentityBar actions={<button>Toggle</button>}>Title</IdentityBar>)
    const action = screen.getByRole("button", { name: "Toggle" })
    expect(action.parentElement).toHaveClass("ml-auto")
  })

  it("omits the actions container when actions is absent", () => {
    const { container } = render(<IdentityBar>Title</IdentityBar>)
    expect(container.querySelector(".ml-auto")).toBeNull()
  })

  it("merges className onto the row", () => {
    const { container } = render(<IdentityBar className="custom-row">Title</IdentityBar>)
    expect(container.firstElementChild).toHaveClass("custom-row")
    expect(container.firstElementChild).toHaveClass("border-b")
  })
})
