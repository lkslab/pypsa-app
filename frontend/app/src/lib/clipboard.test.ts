import { afterEach, describe, expect, it, vi } from "vitest"

import { copyToClipboard, isAbortError } from "@/lib/clipboard"
import { toasts } from "@/test/query-harness"

function stubClipboard(writeText: (text: string) => Promise<void>) {
  vi.stubGlobal("navigator", { clipboard: { writeText } })
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe("copyToClipboard", () => {
  it("writes the text and toasts the default success message", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    stubClipboard(writeText)

    await expect(copyToClipboard("hello")).resolves.toBe(true)
    expect(writeText).toHaveBeenCalledWith("hello")
    expect(toasts()).toEqual([{ kind: "success", message: "Copied to clipboard" }])
  })

  it("toasts a custom success message when given", async () => {
    stubClipboard(vi.fn().mockResolvedValue(undefined))

    await copyToClipboard("hello", "Token copied")
    expect(toasts()).toEqual([{ kind: "success", message: "Token copied" }])
  })

  it("suppresses the success toast when successMessage is null", async () => {
    stubClipboard(vi.fn().mockResolvedValue(undefined))

    await expect(copyToClipboard("hello", null)).resolves.toBe(true)
    expect(toasts()).toEqual([])
  })

  it("toasts the failure message and returns false on rejection", async () => {
    stubClipboard(vi.fn().mockRejectedValue(new Error("denied")))

    await expect(copyToClipboard("hello")).resolves.toBe(false)
    expect(toasts()).toEqual([{ kind: "error", message: "Could not copy to the clipboard" }])
  })
})

describe("isAbortError", () => {
  it("is true only for a DOMException named AbortError", () => {
    expect(isAbortError(new DOMException("aborted", "AbortError"))).toBe(true)
    expect(isAbortError(new DOMException("oops", "NotAllowedError"))).toBe(false)
    expect(isAbortError(new Error("AbortError"))).toBe(false)
    expect(isAbortError("AbortError")).toBe(false)
    expect(isAbortError(undefined)).toBe(false)
  })
})
