/**
 * A seam test that assembles the router, query client and fetch stub, and
 * checks the placeholder sessions page renders its empty state.
 */
import { render, screen } from "@testing-library/react"
import { beforeEach, describe, expect, it } from "vitest"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { AppRoutes } from "./App"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

describe("AppRoutes", () => {
  it("renders the header and an empty state with no sessions", async () => {
    http.route("/api/sessions", [])

    const Wrapper = wrapper(testQueryClient(), ["/"])
    render(
      <Wrapper>
        <AppRoutes />
      </Wrapper>,
    )

    expect(screen.getByRole("banner")).toBeInTheDocument()
    expect(await screen.findByText(/no sessions yet/i)).toBeInTheDocument()
    expect(http.last()?.path).toBe("/api/sessions")
  })
})
