/** The path FileChooser reports on confirm is what gets registered, so it must match what is on screen. */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { apiRequests, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { useFileChooserStore } from "./file-chooser"
import { FileChooser } from "./FileChooser"

const HOME = "/home/ada"
const ALPHA = `${HOME}/alpha`
const BETA = `${HOME}/beta`
const PYPSA = `${HOME}/pypsa-eur`

/** The listings the stub serves, keyed by the path that was asked for. */
const LISTINGS: Record<string, unknown> = {
  [HOME]: {
    path: HOME,
    parent: "/home",
    entries: [
      { name: "alpha", path: ALPHA, kind: "dir", is_git_repo: false },
      { name: "beta", path: BETA, kind: "dir", is_git_repo: false },
      { name: "pypsa-eur", path: PYPSA, kind: "dir", is_git_repo: true },
      { name: "base.nc", path: `${HOME}/base.nc`, kind: "file", is_git_repo: false },
    ],
  },
  [ALPHA]: { path: ALPHA, parent: HOME, entries: [] },
  [BETA]: { path: BETA, parent: HOME, entries: [] },
  [PYPSA]: { path: PYPSA, parent: HOME, entries: [] },
  "/home": {
    path: "/home",
    parent: "/",
    entries: [{ name: "ada", path: HOME, kind: "dir", is_git_repo: false }],
  },
}

let http: FetchStub

beforeEach(() => {
  useFileChooserStore.setState({ lastDir: undefined })
  localStorage.clear()
  http = stubFetch()
  http.route("/api/v1/projects/browse", (request) => {
    const asked = new URL(request.url).searchParams.get("path")
    return LISTINGS[asked ?? HOME] ?? { path: asked, parent: null, entries: [] }
  })
})

const setup = (select: "dir" | "any" = "dir") => {
  const onConfirm = vi.fn()
  renderApp(<FileChooser select={select} confirmLabel="Use this folder" onConfirm={onConfirm} />, {
    stub: http,
  })
  return { onConfirm }
}

const askedPaths = () =>
  apiRequests(http)
    .filter((r) => r.path === "/api/v1/projects/browse")
    .map((r) => new URL(r.url).searchParams.get("path"))

describe("FileChooser", () => {
  it("asks the server without a path when the store is empty", async () => {
    setup()
    await screen.findByRole("option", { name: /alpha/ })
    expect(askedPaths()).toEqual([null])
  })

  it("asks the server with the stored lastDir when set", async () => {
    useFileChooserStore.getState().setLastDir(BETA)
    setup()
    await waitFor(() => expect(askedPaths()).toEqual([BETA]))
  })

  it("recovers to the default root when the persisted lastDir is gone", async () => {
    const GONE = `${HOME}/gone`
    useFileChooserStore.getState().setLastDir(GONE)
    // The first read, for the remembered directory, finds it deleted.
    http.reply({ detail: "Not found" }, 404)
    setup()
    expect(await screen.findByRole("option", { name: /alpha/ })).toBeInTheDocument()
    expect(screen.getByRole("listbox", { name: "Files" })).toBeInTheDocument()
    await waitFor(() => expect(useFileChooserStore.getState().lastDir).toBe(HOME))
  })

  it("entering a folder writes it to the store and never calls onConfirm", async () => {
    const { onConfirm } = setup()
    await userEvent.dblClick(await screen.findByRole("option", { name: /alpha/ }))

    await waitFor(() => expect(askedPaths()).toContain(ALPHA))
    await waitFor(() => expect(useFileChooserStore.getState().lastDir).toBe(ALPHA))
    expect(onConfirm).not.toHaveBeenCalled()
  })

  it("single click highlights, footer shows the path, confirm reports that pick", async () => {
    const { onConfirm } = setup()
    await userEvent.click(await screen.findByRole("option", { name: /alpha/ }))
    expect(screen.getByRole("option", { name: /alpha/ })).toHaveAttribute("aria-selected", "true")
    expect(screen.getByText(ALPHA)).toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: /use this folder/i }))
    expect(onConfirm).toHaveBeenCalledWith({ path: ALPHA, kind: "dir" })
  })

  it("confirm with no highlight reports the current folder as kind dir", async () => {
    const { onConfirm } = setup()
    await screen.findByRole("option", { name: /alpha/ })

    await userEvent.click(screen.getByRole("button", { name: /use this folder/i }))
    expect(onConfirm).toHaveBeenCalledWith({ path: HOME, kind: "dir" })
  })

  it("double click on a folder enters it", async () => {
    setup()
    await userEvent.dblClick(await screen.findByRole("option", { name: /beta/ }))
    await waitFor(() => expect(askedPaths()).toContain(BETA))
  })

  it("keeps option rows out of the tab order, since focus belongs to the listbox", async () => {
    setup("any")
    expect(await screen.findByRole("option", { name: /alpha/ })).toHaveAttribute("tabIndex", "-1")
    expect(screen.getByRole("option", { name: /base\.nc/ })).toHaveAttribute("tabIndex", "-1")
  })

  it("greys .nc rows in dir mode and clicking them does not highlight", async () => {
    setup("dir")
    const ncRow = await screen.findByRole("option", { name: /base\.nc/ })
    expect(ncRow).toHaveClass("opacity-50")

    await userEvent.click(ncRow)
    expect(ncRow).toHaveAttribute("aria-selected", "false")
  })

  it("ArrowDown twice then Enter enters the second folder", async () => {
    setup()
    await screen.findByRole("option", { name: /alpha/ })
    screen.getByRole("listbox").focus()
    await userEvent.keyboard("{ArrowDown}{ArrowDown}{Enter}")
    await waitFor(() => expect(askedPaths()).toContain(BETA))
  })

  it("Backspace at a non-root folder navigates to the parent", async () => {
    setup()
    await userEvent.dblClick(await screen.findByRole("option", { name: /alpha/ }))
    // Alpha's listing is empty, so this confirms the new listing (not the old one) is showing.
    await screen.findByText(/nothing to show here/i)

    screen.getByRole("listbox").focus()
    await userEvent.keyboard("{Backspace}")
    await waitFor(() => expect(askedPaths().at(-1)).toBe(HOME))
  })

  it('typing "py" highlights pypsa-eur', async () => {
    setup()
    await screen.findByRole("option", { name: /alpha/ })
    screen.getByRole("listbox").focus()
    await userEvent.keyboard("py")
    expect(screen.getByRole("option", { name: /pypsa-eur/ })).toHaveAttribute(
      "aria-selected",
      "true",
    )
  })

  it("keeps a failed navigation inside the listing boundary, whose retry refetches the directory", async () => {
    setup()
    await screen.findByRole("option", { name: /alpha/ })

    http.reply({ detail: "Browsing is unavailable." }, 500)
    await userEvent.dblClick(screen.getByRole("option", { name: /beta/ }))

    expect(await screen.findByText("Browsing is unavailable.")).toBeInTheDocument()
    expect(document.querySelector(".animate-pulse")).toBeNull()
    // Only the listing failed: the previous rows stay and navigation remains usable.
    expect(screen.getByRole("option", { name: /alpha/ })).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: /try again/i }))
    expect(await screen.findByText("Nothing to show here.")).toBeInTheDocument()
    expect(screen.queryByText("Browsing is unavailable.")).not.toBeInTheDocument()
  })

  it("keeps focus on the listbox after a row click, so keyboard nav still works", async () => {
    setup()
    await userEvent.click(await screen.findByRole("option", { name: /alpha/ }))
    expect(screen.getByRole("listbox")).toHaveFocus()

    await userEvent.keyboard("{ArrowDown}")
    expect(screen.getByRole("option", { name: /beta/ })).toHaveAttribute("aria-selected", "true")
  })

  it("breadcrumb segment click navigates to its prefix", async () => {
    setup()
    await screen.findByRole("option", { name: /alpha/ })

    await userEvent.click(screen.getByRole("link", { name: "home" }))
    await waitFor(() => expect(askedPaths()).toContain("/home"))
  })

  it("typing a path in the input and pressing Enter navigates", async () => {
    setup()
    await screen.findByRole("option", { name: /alpha/ })

    // Clicking the breadcrumb's trailing area swaps it into an editable path input.
    await userEvent.click(screen.getByTestId("path-trailing"))

    const input = await screen.findByRole("textbox", { name: /path/i })
    await userEvent.clear(input)
    await userEvent.type(input, `${BETA}{Enter}`)

    await waitFor(() => expect(askedPaths()).toContain(BETA))
  })
})
