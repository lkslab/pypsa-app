import { render, waitFor } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import { EChart } from "./EChart"

const setOption = vi.fn()
const dispose = vi.fn()
const resize = vi.fn()
const init = vi.fn(() => ({
  setOption,
  dispose,
  resize,
  on: vi.fn(),
  off: vi.fn(),
  getDom: vi.fn(),
}))

vi.mock("echarts", () => ({ init }))

afterEach(() => {
  vi.clearAllMocks()
})

describe("EChart", () => {
  it("mounts, loads echarts and hands the live instance to onInit", async () => {
    const onInit = vi.fn()
    render(<EChart option={{ series: [] }} onInit={onInit} />)

    await waitFor(() => expect(init).toHaveBeenCalled())
    await waitFor(() => expect(onInit).toHaveBeenCalledWith(expect.objectContaining({ setOption })))
    await waitFor(() =>
      expect(setOption).toHaveBeenCalledWith({ aria: { enabled: true }, series: [] }, true),
    )
  })

  it("inits without a theme name: the option carries its own colours", async () => {
    render(<EChart option={{ series: [] }} />)

    await waitFor(() => expect(init).toHaveBeenCalled())
    expect(init).toHaveBeenCalledWith(expect.any(HTMLDivElement))
    expect(init.mock.calls[0]).toHaveLength(1)
  })

  it("enables the aria text alternative by default", async () => {
    render(<EChart option={{ series: [] }} />)

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    const [applied] = setOption.mock.calls.at(-1) as [Record<string, unknown>]
    expect(applied.aria).toEqual({ enabled: true })
  })

  it("lets an option carrying its own aria win over the default", async () => {
    const aria = { enabled: true, label: { description: "Installed capacity by carrier" } }
    render(<EChart option={{ aria, series: [] }} />)

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    const [applied] = setOption.mock.calls.at(-1) as [Record<string, unknown>]
    expect(applied.aria).toEqual(aria)
  })

  it("passes the option through untouched, title included", async () => {
    render(<EChart option={{ title: { text: "kept" }, series: [] }} />)

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    const [applied] = setOption.mock.calls.at(-1) as [Record<string, unknown>]
    expect(applied.title).toEqual({ text: "kept" })
  })

  it("tells onInit the instance is gone on unmount", async () => {
    const onInit = vi.fn()
    const { unmount } = render(<EChart option={{ series: [] }} onInit={onInit} />)
    await waitFor(() => expect(onInit).toHaveBeenCalledWith(expect.objectContaining({ setOption })))

    unmount()

    expect(dispose).toHaveBeenCalled()
    expect(onInit).toHaveBeenLastCalledWith(null)
  })

  it("runs afterRender only after setOption has applied the option", async () => {
    const calls: string[] = []
    setOption.mockImplementation(() => calls.push("setOption"))
    const afterRender = vi.fn(() => {
      calls.push("afterRender")
      return () => {}
    })
    render(<EChart option={{ series: [] }} afterRender={afterRender} />)

    await waitFor(() =>
      expect(afterRender).toHaveBeenCalledWith(expect.objectContaining({ setOption })),
    )
    expect(calls).toEqual(["setOption", "afterRender"])
  })

  it("runs afterRender again on an option change, the previous dispose first", async () => {
    const calls: string[] = []
    const afterRender = vi.fn(() => {
      const n = afterRender.mock.calls.length
      calls.push(`hook${n}`)
      return () => calls.push(`dispose${n}`)
    })
    const { rerender } = render(<EChart option={{ series: [] }} afterRender={afterRender} />)
    await waitFor(() => expect(afterRender).toHaveBeenCalledTimes(1))

    rerender(<EChart option={{ series: [{ type: "line" }] }} afterRender={afterRender} />)

    await waitFor(() => expect(afterRender).toHaveBeenCalledTimes(2))
    expect(calls).toEqual(["hook1", "dispose1", "hook2"])
  })

  it("runs the dispose and then the hook again on a resize", async () => {
    const calls: string[] = []
    const afterRender = vi.fn(() => {
      const n = afterRender.mock.calls.length
      calls.push(`hook${n}`)
      return () => calls.push(`dispose${n}`)
    })
    let fire: () => void = () => {}
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(cb: () => void) {
          fire = cb
        }
        observe() {}
        disconnect() {}
      },
    )
    try {
      render(<EChart option={{ series: [] }} afterRender={afterRender} />)
      await waitFor(() => expect(afterRender).toHaveBeenCalledTimes(1))

      fire()

      expect(resize).toHaveBeenCalled()
      expect(calls).toEqual(["hook1", "dispose1", "hook2"])
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it("runs the last dispose on unmount, before the chart is disposed", async () => {
    const calls: string[] = []
    dispose.mockImplementation(() => calls.push("chart.dispose"))
    const afterRender = vi.fn(() => () => calls.push("dispose"))
    const { unmount } = render(<EChart option={{ series: [] }} afterRender={afterRender} />)
    await waitFor(() => expect(afterRender).toHaveBeenCalledTimes(1))

    unmount()

    expect(calls).toEqual(["dispose", "chart.dispose"])
  })

  it("no longer takes onOptionSet", () => {
    // @ts-expect-error onOptionSet was replaced by afterRender
    render(<EChart option={{ series: [] }} onOptionSet={() => {}} />)
  })
})
