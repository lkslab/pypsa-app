/**
 * `ChartFrame`'s own field behaviour, isolated from any node view, an edit
 * writes back through `onFrameChange`, and a field backed by a kind default
 * stays genuinely clearable, see the regression this guards against in
 * `Field`'s doc comment.
 */
import { fireEvent, render, screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { ChartFrame } from "./ChartFrame"

describe("ChartFrame", () => {
  it("clears an overridden field to null instead of snapping back to the default", () => {
    const onFrameChange = vi.fn()
    const { rerender } = render(
      <ChartFrame
        frame={{ title: "Custom title" }}
        defaults={{ title: "Default title" }}
        selected
        editable
        onFrameChange={onFrameChange}
      >
        <div />
      </ChartFrame>,
    )

    const title = screen.getByLabelText("title")
    expect(title).toHaveValue("Custom title")

    fireEvent.change(title, { target: { value: "" } })
    expect(onFrameChange).toHaveBeenCalledWith({ title: null })

    // The parent adopts the write (frame.title -> null) and re-renders,
    // the input must stay empty, not resolve back to the kind default.
    rerender(
      <ChartFrame
        frame={{ title: null }}
        defaults={{ title: "Default title" }}
        selected
        editable
        onFrameChange={onFrameChange}
      >
        <div />
      </ChartFrame>,
    )

    expect(screen.getByLabelText("title")).toHaveValue("")
    expect(screen.getByLabelText("title")).toHaveAttribute("placeholder", "Default title")
  })

  it("treats an explicitly empty field as none, not as a fallback to the default", () => {
    const { rerender } = render(
      <ChartFrame
        frame={{ title: "" }}
        defaults={{ title: "Meta title" }}
        selected={false}
        editable
        onFrameChange={vi.fn()}
      >
        <div />
      </ChartFrame>,
    )

    expect(screen.queryByText("Meta title")).not.toBeInTheDocument()

    rerender(
      <ChartFrame frame={{ title: "" }} defaults={{ title: "Meta title" }} selected editable onFrameChange={vi.fn()}>
        <div />
      </ChartFrame>,
    )

    expect(screen.getByLabelText("title")).toHaveValue("")
    expect(screen.getByLabelText("title")).toHaveAttribute("placeholder", "Add a title…")
  })

  it("shows the resolved default as static text once the field isn't being edited", () => {
    render(
      <ChartFrame
        frame={{ title: null }}
        defaults={{ title: "Default title" }}
        selected={false}
        editable
        onFrameChange={vi.fn()}
      >
        <div />
      </ChartFrame>,
    )

    expect(screen.getByText("Default title")).toBeInTheDocument()
    expect(screen.queryByLabelText("title")).not.toBeInTheDocument()
  })
})
