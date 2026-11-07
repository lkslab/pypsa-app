import { beforeEach, describe, expect, it } from "vitest"
import { showDialog, useDialogStore } from "./dialogs"

beforeEach(() => {
  useDialogStore.setState({ open: null })
})

describe("dialog store", () => {
  it("starts with nothing open", () => {
    expect(useDialogStore.getState().open).toBeNull()
  })

  it("holds one dialog at a time — a second request replaces the first", () => {
    showDialog({ kind: "upload-network" })
    showDialog({ kind: "open-local" })
    expect(useDialogStore.getState().open).toEqual({ kind: "open-local" })
  })

  it("carries the subject with the request, so the confirm needs no other source", () => {
    showDialog({
      kind: "delete-network",
      projectId: "p1",
      path: "networks/grid.record",
      label: "grid",
    })
    expect(useDialogStore.getState().open).toEqual({
      kind: "delete-network",
      projectId: "p1",
      path: "networks/grid.record",
      label: "grid",
    })
  })

  it("closes", () => {
    showDialog({ kind: "upload-network" })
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
