/**
 * The spinner defers its own render so a fast query never flashes a loader.
 * Nothing should render before `delay` elapses, the icon should appear after,
 * and passing `delay={0}` should render it immediately.
 */
import { act, render } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { Spinner } from "./spinner"

describe("Spinner", () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it("renders nothing before the delay elapses", () => {
    const { container } = render(<Spinner />)
    expect(container).toBeEmptyDOMElement()
  })

  it("renders the icon once the delay elapses", () => {
    const { container } = render(<Spinner delay={150} />)
    act(() => {
      vi.advanceTimersByTime(150)
    })
    expect(container.querySelector("svg")).toBeInTheDocument()
  })

  it("renders immediately when delay is 0", () => {
    const { container } = render(<Spinner delay={0} />)
    expect(container.querySelector("svg")).toBeInTheDocument()
  })
})
