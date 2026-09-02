/**
 * The tab title. A page owns it while it is mounted and hands it back on the way
 * out, and a page claim beats the shell's baseline however the effects happen to
 * be ordered.
 */
import { createElement } from "react"
import { render, renderHook } from "@testing-library/react"
import { beforeEach, describe, expect, it } from "vitest"
import { useBaselineTitle, useDocumentTitle } from "./document-title"

beforeEach(() => {
  document.title = "PyPSA App"
})

describe("useDocumentTitle", () => {
  it("suffixes the app name and restores the previous title on unmount", () => {
    const { unmount } = renderHook(() => useDocumentTitle("Runs"))
    expect(document.title).toBe("Runs · PyPSA App")

    unmount()
    expect(document.title).toBe("PyPSA App")
  })

  it("shows the bare app name without a title", () => {
    document.title = "stale"
    renderHook(() => useDocumentTitle(undefined))
    expect(document.title).toBe("PyPSA App")
  })

  it("follows a title that changes while mounted, still restoring the original", () => {
    const { rerender, unmount } = renderHook(({ title }: { title: string }) => useDocumentTitle(title), {
      initialProps: { title: "Runs" },
    })

    rerender({ title: "Networks" })
    expect(document.title).toBe("Networks · PyPSA App")

    unmount()
    expect(document.title).toBe("PyPSA App")
  })
})

/** A page below the shell, mounted after it and with its effect running first. */
function Page({ title }: { title?: string }) {
  useDocumentTitle(title)
  return null
}

function Shell({ page, mounted }: { page?: string; mounted: boolean }) {
  useBaselineTitle("Networks")
  return mounted ? createElement(Page, { title: page }) : null
}

describe("useBaselineTitle", () => {
  it("yields to the page below it and takes over again when it leaves", () => {
    // Mounted together: the page's effect runs first, and still wins.
    const { rerender, unmount } = render(createElement(Shell, { mounted: true, page: "grid.nc" }))
    expect(document.title).toBe("grid.nc · PyPSA App")

    rerender(createElement(Shell, { mounted: false }))
    expect(document.title).toBe("Networks · PyPSA App")

    unmount()
    expect(document.title).toBe("PyPSA App")
  })

  it("holds the title while a page waits for the name it will show", () => {
    render(createElement(Shell, { mounted: true }))
    expect(document.title).toBe("Networks · PyPSA App")
  })
})
