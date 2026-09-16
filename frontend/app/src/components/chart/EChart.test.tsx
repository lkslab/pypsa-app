import { render, waitFor } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import { EChart } from "./EChart"
import { HOUSE_DEFAULTS } from "./house-style"

const setOption = vi.fn()
const dispose = vi.fn()
const resize = vi.fn()
const init = vi.fn(() => ({ setOption, dispose, resize }))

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
    await waitFor(() => expect(setOption).toHaveBeenCalledWith({ ...HOUSE_DEFAULTS, series: [] }, true))
  })

  it("tells onInit the instance is gone on unmount", async () => {
    const onInit = vi.fn()
    const { unmount } = render(<EChart option={{ series: [] }} onInit={onInit} />)
    await waitFor(() => expect(onInit).toHaveBeenCalledWith(expect.objectContaining({ setOption })))

    unmount()

    expect(dispose).toHaveBeenCalled()
    expect(onInit).toHaveBeenLastCalledWith(null)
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
