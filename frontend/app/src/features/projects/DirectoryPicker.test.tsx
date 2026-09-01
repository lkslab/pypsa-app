/**
 * The picker is the only place the app shows the user's own filesystem, and the
 * path it reports is what gets registered. What is pinned here is that it walks
 * the tree the backend describes, that in "dir" mode the folder on screen is the
 * one reported (so a register can never adopt a folder the user is not looking
 * at), and that in "nc" mode a folder is a step and a file is the choice.
 */
import { useState } from "react"
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { DirectoryPicker } from "./DirectoryPicker"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const HOME = "/home/ada"

/** The listings the stub serves, keyed by the path that was asked for. */
const LISTINGS: Record<string, unknown> = {
  [HOME]: {
    path: HOME,
    parent: "/home",
    entries: [
      { name: "studies", path: `${HOME}/studies`, kind: "dir", is_git_repo: false },
      { name: "pypsa-eur", path: `${HOME}/pypsa-eur`, kind: "dir", is_git_repo: true },
      { name: "base.nc", path: `${HOME}/base.nc`, kind: "file", is_git_repo: false },
    ],
  },
  [`${HOME}/studies`]: {
    path: `${HOME}/studies`,
    parent: HOME,
    entries: [{ name: "nordics.nc", path: `${HOME}/studies/nordics.nc`, kind: "file" }],
  },
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  // The backend defaults an absent path to the home directory, so an unasked-for
  // path answers with the home listing.
  http.route("/api/v1/projects/browse", (request) => {
    const asked = new URL(request.url).searchParams.get("path")
    return LISTINGS[asked ?? HOME] ?? { path: asked, parent: null, entries: [] }
  })
})

const setup = (mode: "dir" | "nc" = "dir") => {
  const onChange = vi.fn()
  const Wrapper = wrapper(testQueryClient())
  render(
    <Wrapper>
      <DirectoryPicker mode={mode} onChange={onChange} />
    </Wrapper>,
  )
  return { onChange }
}

const askedPaths = () =>
  http.requests
    .filter((r) => r.path === "/api/v1/projects/browse")
    .map((r) => new URL(r.url).searchParams.get("path"))

describe("DirectoryPicker in dir mode", () => {
  it("lists the folders of the home directory and marks the checkouts", async () => {
    setup()
    expect(await screen.findByRole("button", { name: /studies/ })).toBeInTheDocument()
    const repo = screen.getByRole("button", { name: /pypsa-eur/ })
    expect(repo).toHaveTextContent("repo")
    expect(screen.getByRole("button", { name: /studies/ })).not.toHaveTextContent("repo")
  })

  it("reports the home directory it opened on, without waiting for a click", async () => {
    const { onChange } = setup()
    await waitFor(() => expect(onChange).toHaveBeenCalledWith(HOME))
  })

  it("steps into a folder and reports it as the pick", async () => {
    const { onChange } = setup()
    await userEvent.click(await screen.findByRole("button", { name: /studies/ }))

    await waitFor(() => expect(askedPaths()).toContain(`${HOME}/studies`))
    await waitFor(() => expect(onChange).toHaveBeenLastCalledWith(`${HOME}/studies`))
  })

  it("walks back up through the parent the listing names", async () => {
    const { onChange } = setup()
    await userEvent.click(await screen.findByRole("button", { name: /studies/ }))
    await screen.findByText(`${HOME}/studies`)

    await userEvent.click(screen.getByRole("button", { name: /up one level/i }))
    await waitFor(() => expect(onChange).toHaveBeenLastCalledWith(HOME))
  })

  /**
   * The report is once per directory, not once per render. A caller that passes
   * an inline arrow — the normal way — and keeps its own state from it would
   * otherwise have that state overwritten on every render it causes.
   */
  it("reports a directory once, however often it is re-rendered", async () => {
    const seen: string[] = []
    const Wrapper = wrapper(testQueryClient())
    const Host = () => {
      const [edited, setEdited] = useState("")
      return (
        <>
          <DirectoryPicker
            mode="dir"
            onChange={(p) => {
              seen.push(p)
              setEdited(p)
            }}
          />
          <input aria-label="target" value={edited} onChange={(e) => setEdited(e.target.value)} />
        </>
      )
    }
    render(
      <Wrapper>
        <Host />
      </Wrapper>,
    )

    await waitFor(() => expect(seen).toEqual([HOME]))
    await userEvent.type(screen.getByLabelText("target"), "/wf")
    expect(screen.getByLabelText("target")).toHaveValue(`${HOME}/wf`)
    expect(seen).toEqual([HOME])
  })

  it("does not ask for files, since only a folder can be a project", async () => {
    setup()
    await screen.findByRole("button", { name: /studies/ })
    const files = http.requests
      .filter((r) => r.path === "/api/v1/projects/browse")
      .map((r) => new URL(r.url).searchParams.get("files"))
    expect(files).not.toContain("nc")
  })
})

describe("DirectoryPicker in nc mode", () => {
  it("asks for the .nc files as well", async () => {
    setup("nc")
    await waitFor(() =>
      expect(
        http.requests.some((r) => r.url.includes("/api/v1/projects/browse") && r.url.includes("files=nc")),
      ).toBe(true),
    )
  })

  it("picks a file and leaves folders as the way to it", async () => {
    const { onChange } = setup("nc")
    await userEvent.click(await screen.findByRole("button", { name: /studies/ }))
    // Stepping into a folder is not a pick here: only a file can be a network.
    expect(onChange).not.toHaveBeenCalled()

    await userEvent.click(await screen.findByRole("button", { name: /nordics\.nc/ }))
    expect(onChange).toHaveBeenCalledWith(`${HOME}/studies/nordics.nc`)
  })
})
