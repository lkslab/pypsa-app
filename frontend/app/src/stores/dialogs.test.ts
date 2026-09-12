import { beforeEach, describe, expect, it } from "vitest"
import type { NetworkResponse } from "@/lib/api/client"
import { showDialog, useDialogStore } from "./dialogs"

beforeEach(() => {
  useDialogStore.setState({ open: null })
})

describe("dialog store", () => {
  it("starts with nothing open", () => {
    expect(useDialogStore.getState().open).toBeNull()
  })

  it("holds one dialog at a time — a second request replaces the first", () => {
    showDialog({ kind: "uploadNetwork" })
    showDialog({ kind: "open-local" })
    expect(useDialogStore.getState().open).toEqual({ kind: "open-local" })
  })

  it("carries the subject with the request, so the confirm needs no other source", () => {
    showDialog({ kind: "deleteNetwork", id: "n1", label: "grid.nc", admin: true })
    expect(useDialogStore.getState().open).toEqual({
      kind: "deleteNetwork",
      id: "n1",
      label: "grid.nc",
      admin: true,
    })
  })

  it("keeps the whole network on a rename request", () => {
    const network = { id: "n1", name: "Grid" } as NetworkResponse
    showDialog({ kind: "renameNetwork", network })
    const open = useDialogStore.getState().open
    expect(open?.kind).toBe("renameNetwork")
    expect(open && "network" in open && open.network).toBe(network)
  })

  it("closes", () => {
    showDialog({ kind: "uploadNetwork" })
    useDialogStore.getState().close()
    expect(useDialogStore.getState().open).toBeNull()
  })

  it("closing when nothing is open is harmless", () => {
    useDialogStore.getState().close()
    expect(useDialogStore.getState().open).toBeNull()
  })

  it("accepts the open-local request kind", () => {
    showDialog({ kind: "open-local" })
    expect(useDialogStore.getState().open).toEqual({ kind: "open-local" })
  })
})
