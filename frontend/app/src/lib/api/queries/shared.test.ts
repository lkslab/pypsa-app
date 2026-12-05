import { describe, expect, it } from "vitest"
import { clickToastAction, toasts } from "@/test/query-harness"
import { ApiError } from "@/lib/api/errors"
import { useDialogStore } from "@/stores/dialogs"
import { buildFilterQ, gated, showApiError } from "./shared"

const parse = (q: string | undefined) => (q === undefined ? undefined : JSON.parse(q))

describe("buildFilterQ", () => {
  it("is undefined when nothing is filtered", () => {
    expect(buildFilterQ("", {})).toBeUndefined()
    expect(buildFilterQ("   ", { status: [] })).toBeUndefined()
  })

  it("emits a bare node for a single condition", () => {
    expect(parse(buildFilterQ(" coal ", {}))).toEqual({ type: "text", value: "coal" })
    expect(parse(buildFilterQ("", { status: ["ok"] }))).toEqual({
      type: "in",
      field: "status",
      values: ["ok"],
    })
  })

  it("ands search and facets together", () => {
    expect(parse(buildFilterQ("coal", { status: ["ok", "failed"], backend: [] }))).toEqual({
      type: "and",
      children: [
        { type: "text", value: "coal" },
        { type: "in", field: "status", values: ["ok", "failed"] },
      ],
    })
  })
})

describe("showApiError", () => {
  it("surfaces a refused write as an error toast", () => {
    showApiError(new ApiError(403, "You do not have permission to do that."))
    expect(toasts()).toEqual([{ kind: "error", message: "You do not have permission to do that." }])
  })

  it("adds a View usage action to a 402 that opens Settings on Usage", () => {
    useDialogStore.setState({ open: null })
    showApiError(new ApiError(402, "Out of credit"))
    expect(toasts()).toEqual([{ kind: "error", message: "Out of credit", action: "View usage" }])
    clickToastAction()
    expect(useDialogStore.getState().open).toEqual({ kind: "settings", section: "usage" })
  })

  it("shows the message of any other failure", () => {
    showApiError(new ApiError(500, "Boom"))
    expect(toasts()).toEqual([{ kind: "error", message: "Boom" }])
  })

  it("stringifies a thrown non-Error", () => {
    showApiError("plain string")
    expect(toasts()).toEqual([{ kind: "error", message: "plain string" }])
  })
})

describe("gated", () => {
  it("lets opts.enabled narrow the query's own gate, never lift it", () => {
    expect(gated({ enabled: false }, { enabled: true }).enabled).toBe(false)
    expect(gated({ enabled: true }, { enabled: false }).enabled).toBe(false)
    expect(gated({ enabled: true }).enabled).toBe(true)
    expect(gated({ enabled: true }, undefined, false).enabled).toBe(false)
  })

  it("passes the other options through", () => {
    expect(gated({}, { throwOnError: false })).toMatchObject({ throwOnError: false, enabled: true })
  })
})
