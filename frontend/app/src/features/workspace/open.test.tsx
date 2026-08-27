/**
 * Opening an artifact from a global list is standalone navigation. It never
 * lands in a project workspace, whatever the tab store happens to hold.
 */
import { act, renderHook } from "@testing-library/react"
import { useLocation } from "react-router"
import { describe, expect, it } from "vitest"
import { testQueryClient, wrapper } from "@/test/query-harness"
import { useOpenStandalone } from "./open"

const setup = () => {
  const Wrapper = wrapper(testQueryClient(), ["/networks"])
  return renderHook(() => ({ open: useOpenStandalone(), location: useLocation() }), { wrapper: Wrapper })
}

describe("useOpenStandalone", () => {
  it("sends a network to its own page", () => {
    const { result } = setup()
    act(() => result.current.open({ kind: "network", networkId: "n1" }))
    expect(result.current.location.pathname).toBe("/networks/n1")
  })

  it("sends a report to the projects list, having no page of its own", () => {
    const { result } = setup()
    act(() => result.current.open({ kind: "report", reportId: "r1" }))
    expect(result.current.location.pathname).toBe("/projects")
  })
})
