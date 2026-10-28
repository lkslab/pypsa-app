/**
 * The boundary keeps a broken view from taking the whole shell down. What
 * matters is that the fallback never leaks the raw exception text by default,
 * that clicking Show details reveals it, and that Reload view gives the
 * child tree another chance to render. A chunk a rebuild removed asks for a
 * reload of the app instead.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { useState } from "react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { ErrorBoundary } from "./ErrorBoundary"

function Boom({ message }: { message: string }): never {
  throw new Error(message)
}

function Flaky({ shouldThrow }: { shouldThrow: boolean }) {
  if (shouldThrow) throw new Error("boom")
  return <div>recovered</div>
}

function RecoverableTree() {
  const [shouldThrow, setShouldThrow] = useState(true)
  return (
    <div>
      <button onClick={() => setShouldThrow(false)}>fix child</button>
      <ErrorBoundary>
        <Flaky shouldThrow={shouldThrow} />
      </ErrorBoundary>
    </div>
  )
}

describe("ErrorBoundary", () => {
  // React logs caught render errors to console.error. The boundary is doing
  // its job, so silence the noise rather than asserting on it.
  beforeEach(() => {
    vi.spyOn(console, "error").mockImplementation(() => {})
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it("shows the generic headline and hides the thrown message", () => {
    render(
      <ErrorBoundary>
        <Boom message="secret failure detail" />
      </ErrorBoundary>,
    )
    expect(screen.getByText("This view ran into a problem.")).toBeInTheDocument()
    expect(screen.queryByText(/secret failure detail/)).not.toBeInTheDocument()
  })

  it("reveals the thrown message after clicking Show details", async () => {
    const user = userEvent.setup()
    render(
      <ErrorBoundary>
        <Boom message="secret failure detail" />
      </ErrorBoundary>,
    )
    await user.click(screen.getByRole("button", { name: "Show details" }))
    expect(await screen.findByText("secret failure detail")).toBeInTheDocument()
  })

  it("clears a caught error when resetKey changes", () => {
    const { rerender } = render(
      <ErrorBoundary resetKey="/a">
        <Flaky shouldThrow={true} />
      </ErrorBoundary>,
    )
    expect(screen.getByText("This view ran into a problem.")).toBeInTheDocument()

    rerender(
      <ErrorBoundary resetKey="/b">
        <Flaky shouldThrow={false} />
      </ErrorBoundary>,
    )
    expect(screen.getByText("recovered")).toBeInTheDocument()
  })

  it("renders children again after Reload view once the child stops throwing", async () => {
    const user = userEvent.setup()
    render(<RecoverableTree />)
    expect(screen.getByText("This view ran into a problem.")).toBeInTheDocument()

    await user.click(screen.getByText("fix child"))
    await user.click(screen.getByRole("button", { name: "Reload view" }))

    expect(await screen.findByText("recovered")).toBeInTheDocument()
  })

  it("offers a reload of the app when a view's chunk is gone after a rebuild", async () => {
    const user = userEvent.setup()
    const reload = vi.fn()
    vi.stubGlobal("location", { ...window.location, reload })
    render(
      <ErrorBoundary>
        <Boom message="Failed to fetch dynamically imported module: /assets/RunPage-abc.js" />
      </ErrorBoundary>,
    )
    expect(screen.getByText("The app was updated since this page loaded.")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Show details" })).not.toBeInTheDocument()

    await user.click(screen.getByRole("button", { name: "Reload app" }))
    expect(reload).toHaveBeenCalledOnce()
    vi.unstubAllGlobals()
  })
})
