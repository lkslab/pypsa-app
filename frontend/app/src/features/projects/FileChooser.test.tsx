/** The path FileChooser reports on confirm is what gets registered, so it must match what is on screen. */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { useFileChooserStore } from "@/stores/file-chooser"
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
  [BETA]: {
    path: BETA,
    parent: HOME,
    entries: [{ name: "solved.nc", path: `${BETA}/solved.nc`, kind: "file", is_git_repo: false }],
  },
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

const setup = (select: "dir" | "file" = "dir") => {
  const onConfirm = vi.fn()
  const Wrapper = wrapper(testQueryClient())
  render(
    <Wrapper>
      <FileChooser select={select} confirmLabel="Use this folder" onConfirm={onConfirm} />
    </Wrapper>,
  )
  return { onConfirm }
}

/** "files" mode has its own handler shape, so it cannot share `setup`'s spread props. */
const setupMany = () => {
  const onConfirm = vi.fn()
  const Wrapper = wrapper(testQueryClient())
  render(
    <Wrapper>
      <FileChooser select="files" confirmLabel="Continue" onConfirm={onConfirm} />
    </Wrapper>,
  )
  return { onConfirm }
}

const askedPaths = () =>
  http.requests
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
    setup("file")
    expect(await screen.findByRole("option", { name: /alpha/ })).toHaveAttribute("tabIndex", "-1")
    expect(screen.getByRole("option", { name: /base\.nc/ })).toHaveAttribute("tabIndex", "-1")
  })

  it("in file mode only a file is a pick: folders navigate, the open folder confirms nothing", async () => {
    const { onConfirm } = setup("file")
    const confirm = () => screen.getByRole("button", { name: "Use this folder" })
    await screen.findByRole("option", { name: /alpha/ })
    expect(confirm()).toBeDisabled()

    await userEvent.click(screen.getByRole("option", { name: /alpha/ }))
    expect(confirm()).toBeDisabled()

    await userEvent.click(screen.getByRole("option", { name: /base\.nc/ }))
    expect(confirm()).toBeEnabled()
    await userEvent.click(confirm())
    expect(onConfirm).toHaveBeenCalledWith({ path: `${HOME}/base.nc`, kind: "file" })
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
    expect(screen.getByRole("option", { name: /pypsa-eur/ })).toHaveAttribute("aria-selected", "true")
  })

  it("a 404 on navigation keeps the previous listing and shows the error inline", async () => {
    setup()
    await screen.findByRole("option", { name: /alpha/ })

    http.reply({ detail: "That is no longer there." }, 404)
    await userEvent.dblClick(screen.getByRole("option", { name: /beta/ }))

    await screen.findByText(/that is no longer there/i)
    expect(screen.getByRole("option", { name: /alpha/ })).toBeInTheDocument()
    expect(useFileChooserStore.getState().lastDir).not.toBe(BETA)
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

describe("FileChooser in files mode", () => {
  const continueButton = () => screen.getByRole("button", { name: "Continue" })

  it("a click ticks a file, the footer counts, confirm reports every tick", async () => {
    const { onConfirm } = setupMany()
    expect(await screen.findByRole("listbox")).toHaveAttribute("aria-multiselectable", "true")
    expect(continueButton()).toBeDisabled()

    await userEvent.click(await screen.findByRole("option", { name: /base\.nc/ }))
    expect(screen.getByRole("option", { name: /base\.nc/ })).toHaveAttribute("aria-selected", "true")
    expect(screen.getByText("1 file chosen")).toBeInTheDocument()

    await userEvent.click(continueButton())
    expect(onConfirm).toHaveBeenCalledWith([{ path: `${HOME}/base.nc`, kind: "file" }])
  })

  it("a second click unticks, and Continue disables again at zero", async () => {
    const { onConfirm } = setupMany()
    const row = await screen.findByRole("option", { name: /base\.nc/ })
    await userEvent.click(row)
    await userEvent.click(row)

    expect(row).toHaveAttribute("aria-selected", "false")
    expect(screen.queryByText(/chosen/)).not.toBeInTheDocument()
    expect(continueButton()).toBeDisabled()
    expect(onConfirm).not.toHaveBeenCalled()
  })

  it("a folder is never ticked; double click still enters it", async () => {
    const { onConfirm } = setupMany()
    const alpha = await screen.findByRole("option", { name: /alpha/ })
    await userEvent.click(alpha)
    expect(alpha).toHaveAttribute("aria-selected", "false")
    expect(continueButton()).toBeDisabled()

    await userEvent.dblClick(alpha)
    await waitFor(() => expect(askedPaths()).toContain(ALPHA))
    expect(onConfirm).not.toHaveBeenCalled()
  })

  it("ticks survive navigation, so files from two folders go together in tick order", async () => {
    const { onConfirm } = setupMany()
    await userEvent.click(await screen.findByRole("option", { name: /base\.nc/ }))
    await userEvent.dblClick(screen.getByRole("option", { name: /beta/ }))
    await userEvent.click(await screen.findByRole("option", { name: /solved\.nc/ }))
    expect(screen.getByText("2 files chosen")).toBeInTheDocument()

    screen.getByRole("listbox").focus()
    await userEvent.keyboard("{Backspace}")
    expect(await screen.findByRole("option", { name: /base\.nc/ })).toHaveAttribute("aria-selected", "true")

    await userEvent.click(continueButton())
    expect(onConfirm).toHaveBeenCalledWith([
      { path: `${HOME}/base.nc`, kind: "file" },
      { path: `${BETA}/solved.nc`, kind: "file" },
    ])
  })

  it("Space ticks the highlighted file and Enter toggles it rather than confirming", async () => {
    const { onConfirm } = setupMany()
    await screen.findByRole("option", { name: /base\.nc/ })
    screen.getByRole("listbox").focus()
    await userEvent.keyboard("ba")
    const row = screen.getByRole("option", { name: /base\.nc/ })
    expect(row).toHaveAttribute("aria-selected", "false")

    await userEvent.keyboard(" ")
    expect(row).toHaveAttribute("aria-selected", "true")
    await userEvent.keyboard("{Enter}")
    expect(row).toHaveAttribute("aria-selected", "false")
    expect(onConfirm).not.toHaveBeenCalled()
  })

  it("single modes are not multiselectable", async () => {
    setup("file")
    expect(await screen.findByRole("listbox")).not.toHaveAttribute("aria-multiselectable")
  })
})
