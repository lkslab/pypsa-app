/** The board query's refetch policy: it keys on the listing's record version and refetches on focus. */
import { act, waitFor } from "@testing-library/react"
import { focusManager } from "@tanstack/react-query"
import { describe, expect, it } from "vitest"
import { NETWORK_ENTRY, renderAppHook, stubFetch } from "@/test/query-harness"
import type { Board } from "@/lib/api/types"
import { boardKeys, useBoard } from "./boards"
import { useProjectNetworks } from "./networks"

const LIST = "/api/v1/projects/p1/networks"
const BOARD = "/api/v1/projects/p1/boards/network"
const PATH = NETWORK_ENTRY.path
const board = (version: string): Board => ({
  scope_kind: "network",
  scope_id: PATH,
  name: "base",
  version,
  figures: [],
  hidden: [],
  skipped: [],
})

describe("useBoard", () => {
  it("keys the board on the listing's record version and refetches under a new one", async () => {
    const http = stubFetch()
    let version = "v1"
    http.route(LIST, () => ({ data: [{ ...NETWORK_ENTRY, version }] }))
    http.route(BOARD, () => board(version))
    const { result, client } = renderAppHook(
      () => ({ board: useBoard("p1", "network", PATH), listing: useProjectNetworks("p1") }),
      { stub: http },
    )
    await waitFor(() => expect(result.current.board.data?.version).toBe("v1"))
    expect(client.getQueryData(boardKeys.board("p1", "network", PATH, "v1"))).toBeDefined()

    version = "v2"
    await act(() => result.current.listing.refetch())
    await waitFor(() => expect(result.current.board.data?.version).toBe("v2"))
    expect(client.getQueryData(boardKeys.board("p1", "network", PATH, "v2"))).toBeDefined()
  })

  it("refetches the board on window focus while other queries stay off", async () => {
    const http = stubFetch()
    http.route(LIST, { data: [NETWORK_ENTRY] })
    http.route(BOARD, board("v1"))
    const { result } = renderAppHook(
      () => ({ board: useBoard("p1", "network", PATH), listing: useProjectNetworks("p1") }),
      { stub: http },
    )
    await waitFor(() => expect(result.current.board.isSuccess).toBe(true))
    const count = (path: string) => http.requests.filter((r) => r.path === path).length
    expect([count(BOARD), count(LIST)]).toEqual([1, 1])

    await act(async () => {
      focusManager.setFocused(false)
      focusManager.setFocused(true)
    })
    await waitFor(() => expect(count(BOARD)).toBe(2))
    expect(count(LIST)).toBe(1)
  })
})
