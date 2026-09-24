/**
 * usePendingImports' label: a file's name verbatim, or a URL's last path
 * segment with any query string or fragment stripped first, so a signed
 * URL's token never leaks into the sidebar's pending row.
 */
import { renderHook } from "@testing-library/react"
import { afterEach, describe, expect, it } from "vitest"
import { queryClient } from "../query-client"
import { wrapper } from "@/test/query-harness"
import { NETWORK_IMPORT_KEY, usePendingImports } from "./networks"

function pend(source: { file: File; projectId?: string } | { url: string; projectId?: string }) {
  const mutation = queryClient.getMutationCache().build(queryClient, {
    mutationKey: NETWORK_IMPORT_KEY,
    mutationFn: () => new Promise(() => {}),
  })
  void mutation.execute(source)
}

const renderPending = (projectId: string) =>
  renderHook(() => usePendingImports(projectId), { wrapper: wrapper(queryClient) })

afterEach(() => {
  queryClient.getMutationCache().clear()
})

describe("usePendingImports label", () => {
  it("uses the file name verbatim", () => {
    pend({ file: new File(["x"], "network.nc"), projectId: "p1" })
    const { result } = renderPending("p1")
    expect(result.current[0]?.label).toBe("network.nc")
  })

  it("takes a URL's last path segment", () => {
    pend({ url: "https://host/path/to/network.nc", projectId: "p1" })
    const { result } = renderPending("p1")
    expect(result.current[0]?.label).toBe("network.nc")
  })

  it("strips a query string before taking the last segment, so a token never leaks in", () => {
    pend({ url: "https://host/net.nc?token=secret", projectId: "p1" })
    const { result } = renderPending("p1")
    expect(result.current[0]?.label).toBe("net.nc")
  })

  it("strips a fragment too", () => {
    pend({ url: "https://host/net.nc#section", projectId: "p1" })
    const { result } = renderPending("p1")
    expect(result.current[0]?.label).toBe("net.nc")
  })

  it("drops a trailing slash before reading the segment", () => {
    pend({ url: "https://host/path/net.nc/", projectId: "p1" })
    const { result } = renderPending("p1")
    expect(result.current[0]?.label).toBe("net.nc")
  })
})
