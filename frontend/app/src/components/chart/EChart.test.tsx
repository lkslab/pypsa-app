import { render, waitFor } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import { EChart } from "./EChart"
import { HOUSE_DEFAULTS } from "./house-style"
import { layoutOption } from "./layout"

const setOption = vi.fn()
const dispose = vi.fn()
const resize = vi.fn()
const on = vi.fn()
const off = vi.fn()
const getDom = vi.fn(() => document.createElement("div"))
const init = vi.fn(() => ({ setOption, dispose, resize, on, off, getDom }))

vi.mock("echarts", () => ({ init }))
vi.mock("echarts/theme/dark", () => ({}))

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
      expect(setOption).toHaveBeenCalledWith(
        { ...HOUSE_DEFAULTS, aria: { enabled: true }, ...layoutOption({ series: [] }) },
        true,
      ),
    )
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

  it("runs the option through layoutOption before setOption, e.g. dropping title", async () => {
    render(<EChart option={{ title: { text: "dropped" }, series: [] }} />)

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    const [applied] = setOption.mock.calls.at(-1) as [Record<string, unknown>]
    expect(applied).not.toHaveProperty("title")
  })

  it("tells onInit the instance is gone on unmount", async () => {
    const onInit = vi.fn()
    const { unmount } = render(<EChart option={{ series: [] }} onInit={onInit} />)
    await waitFor(() => expect(onInit).toHaveBeenCalledWith(expect.objectContaining({ setOption })))

    unmount()

    expect(dispose).toHaveBeenCalled()
    expect(onInit).toHaveBeenLastCalledWith(null)
  })

  it("follows the pointer over the series for the hover card, and lets go on unmount", async () => {
    const { unmount } = render(<EChart option={{ series: [] }} />)
    await waitFor(() => expect(on).toHaveBeenCalledWith("mouseover", expect.any(Function)))

    unmount()

    expect(off).toHaveBeenCalledWith("mouseover", expect.any(Function))
  })

  it("fires onOptionSet only after setOption has applied the option", async () => {
    const calls: string[] = []
    setOption.mockImplementation(() => calls.push("setOption"))
    const onOptionSet = vi.fn(() => calls.push("onOptionSet"))
    render(<EChart option={{ series: [] }} onOptionSet={onOptionSet} />)

    await waitFor(() => expect(onOptionSet).toHaveBeenCalledWith(expect.objectContaining({ setOption })))
    expect(calls).toEqual(["setOption", "onOptionSet"])
  })

  it("fires onOptionSet again when the option changes", async () => {
    const onOptionSet = vi.fn()
    const { rerender } = render(<EChart option={{ series: [] }} onOptionSet={onOptionSet} />)
    await waitFor(() => expect(onOptionSet).toHaveBeenCalledTimes(1))

    rerender(<EChart option={{ series: [{ type: "line" }] }} onOptionSet={onOptionSet} />)

    await waitFor(() => expect(onOptionSet).toHaveBeenCalledTimes(2))
  })
})
