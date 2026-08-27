/**
 * The standalone-page counterpart to useTabField. Second-level nav (which lens,
 * which section) lives in the URL so a runs page is a shareable address, without
 * the TabContext the workspace tabs carry.
 */
import type { ReactNode } from "react"
import { act, renderHook } from "@testing-library/react"
import { MemoryRouter, useLocation, useNavigate, useNavigationType } from "react-router"
import { describe, expect, it } from "vitest"
import { useUrlField } from "./use-url-field"

const wrapper = (initial = "/runs/r1") =>
  function Wrapper({ children }: { children: ReactNode }) {
    return <MemoryRouter initialEntries={[initial]}>{children}</MemoryRouter>
  }

const setup = (opts?: { push?: boolean }, initial?: string) =>
  renderHook(
    () => ({
      field: useUrlField("tab", "overview", opts),
      loc: useLocation(),
      nav: useNavigationType(),
      navigate: useNavigate(),
    }),
    { wrapper: wrapper(initial) },
  )

describe("useUrlField", () => {
  it("returns the fallback when the param is absent", () => {
    const { result } = setup()
    expect(result.current.field[0]).toBe("overview")
  })

  it("reads a present param over the fallback", () => {
    const { result } = setup(undefined, "/runs/r1?tab=logs")
    expect(result.current.field[0]).toBe("logs")
  })

  it("writes a non-fallback value to the URL", () => {
    const { result } = setup()
    act(() => result.current.field[1]("logs"))
    expect(result.current.loc.search).toBe("?tab=logs")
    expect(result.current.field[0]).toBe("logs")
  })

  it("deletes the param when the value returns to the fallback", () => {
    const { result } = setup(undefined, "/runs/r1?tab=logs")
    act(() => result.current.field[1]("overview"))
    expect(result.current.loc.search).toBe("")
    expect(result.current.field[0]).toBe("overview")
  })

  it("replaces the history entry by default", () => {
    const { result } = setup()
    act(() => result.current.field[1]("logs"))
    expect(result.current.nav).toBe("REPLACE")
  })

  it("pushes a history entry with push:true", () => {
    const { result } = setup({ push: true })
    act(() => result.current.field[1]("logs"))
    expect(result.current.nav).toBe("PUSH")
    // The pushed entry can be walked back off.
    act(() => result.current.navigate(-1))
    expect(result.current.loc.search).toBe("")
  })
})
