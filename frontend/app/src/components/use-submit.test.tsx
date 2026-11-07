/** useSubmit turns a mutation's rejection into one inline sentence and exposes pending; driven over a real mutation on stubFetch. */
import { act, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it } from "vitest"
import { useRegister } from "@/lib/api/queries"
import { renderAppHook, stubFetch, type FetchStub } from "@/test/query-harness"
import { useSubmit } from "./use-submit"

const PATH = "/api/v1/auth/register"
const VARS = { username: "ada", email: "ada@example.org", password: "hunter22" }

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

type Opts = Parameters<typeof useSubmit<typeof VARS, unknown>>[1]

const setup = (opts?: Opts) => renderAppHook(() => useSubmit(useRegister(), opts), { stub: http })

describe("useSubmit", () => {
  it("surfaces the server detail of a 409", async () => {
    http.route(PATH, { detail: "Username taken" }, 409)
    const { result } = setup()
    await act(() => result.current.submit(VARS))
    expect(result.current.error).toBe("Username taken")
  })

  it("lets `message` replace the sentence, falling back when it returns undefined", async () => {
    http.route(PATH, { detail: "Username taken" }, 409)
    const { result, rerender } = setup({
      message: (e) => (e.status === 409 ? "Pick another name." : undefined),
    })
    await act(() => result.current.submit(VARS))
    expect(result.current.error).toBe("Pick another name.")

    http.route(PATH, { detail: "Nope" }, 400)
    rerender()
    await act(() => result.current.submit(VARS))
    expect(result.current.error).toBe("Nope")
  })

  it("clears the error on the next submit and calls onSuccess with the data", async () => {
    const seen: unknown[] = []
    http.route(PATH, { detail: "Username taken" }, 409)
    const { result } = setup({ onSuccess: (data) => seen.push(data) })
    await act(() => result.current.submit(VARS))
    expect(result.current.error).toBe("Username taken")

    http.route(PATH, { message: "ok" }, 201)
    await act(() => result.current.submit(VARS))
    expect(result.current.error).toBeNull()
    expect(seen).toEqual([{ message: "ok" }])
  })

  it("reports pending while the request is in flight", async () => {
    let release: () => void = () => {}
    const gate = new Promise<void>((r) => (release = r))
    http.route(PATH, async () => {
      await gate
      return { message: "ok" }
    })
    const { result } = setup()
    expect(result.current.pending).toBe(false)
    let done: Promise<void> = Promise.resolve()
    act(() => {
      done = result.current.submit(VARS)
    })
    await waitFor(() => expect(result.current.pending).toBe(true))
    release()
    await act(() => done)
    await waitFor(() => expect(result.current.pending).toBe(false))
  })

  it("starts from initialError and clearError drops it", () => {
    const { result } = setup({ initialError: "Sign-in failed." })
    expect(result.current.error).toBe("Sign-in failed.")
    act(() => result.current.clearError())
    expect(result.current.error).toBeNull()
  })

  it("does not turn an onSuccess throw into the form error", async () => {
    http.route(PATH, { message: "ok" }, 201)
    const { result } = setup({
      onSuccess: () => {
        throw new Error("boom")
      },
    })
    await act(async () => {
      await expect(result.current.submit(VARS)).rejects.toThrow("boom")
    })
    expect(result.current.error).toBeNull()
  })
})
