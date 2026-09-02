/**
 * The upload dialog's job is to hand a source to the import mutation and then
 * get out of the way. An import runs for minutes, so a dialog that waits for it
 * holds the whole UI hostage — the closing is the behaviour under test here.
 */
import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { toast } from "sonner"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { AuthProvider } from "@/stores/auth"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { UploadNetworkDialog } from "./dialogs"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

// Pass the queue call straight through: the POST stays observable without the
// dialog waiting on a poll loop that has no backend to poll.
vi.mock("@/lib/api/tasks", () => ({
  runTask: vi.fn(async (_label: string, queue: () => Promise<unknown>) => queue()),
}))

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

const setup = () => {
  const onOpenChange = vi.fn()
  const Wrapper = wrapper(testQueryClient())
  render(
    <Wrapper>
      <UploadNetworkDialog open onOpenChange={onOpenChange} />
    </Wrapper>,
  )
  return { onOpenChange }
}

const importButton = () => screen.getByRole("button", { name: "Import" })
const fileInput = () => document.querySelector<HTMLInputElement>('input[type="file"]')!

describe("UploadNetworkDialog", () => {
  it("closes as soon as a URL import starts, rather than waiting it out", async () => {
    const { onOpenChange } = setup()
    await userEvent.click(screen.getByRole("tab", { name: /from url/i }))
    await userEvent.type(screen.getByLabelText(/url to network file/i), "https://example.org/grid.nc")
    await userEvent.click(importButton())

    // Asserted without waiting: the close cannot be contingent on the import
    // finishing, which is the whole point of the change.
    expect(onOpenChange).toHaveBeenCalledWith(false)
    await waitFor(() =>
      expect(
        http.requests.some((r) => r.method === "POST" && r.path === "/api/v1/networks/from-url"),
      ).toBe(true),
    )
  })

  it("sends a .nc file upload and closes at once", async () => {
    const { onOpenChange } = setup()
    const file = new File(["netcdf"], "grid.nc", { type: "application/x-netcdf" })
    fireEvent.change(fileInput(), { target: { files: [file] } })

    await waitFor(() => expect(importButton()).toBeEnabled())
    await userEvent.click(importButton())

    expect(onOpenChange).toHaveBeenCalledWith(false)
    // Method and path only: the fetch stub cannot read a FormData body.
    await waitFor(() =>
      expect(
        http.requests.some((r) => r.method === "POST" && r.path === "/api/v1/networks/"),
      ).toBe(true),
    )
  })

  it.each(["grid.h5", "grid.xlsx"])("also accepts a %s upload", async (name) => {
    const { onOpenChange } = setup()
    const file = new File(["data"], name, { type: "application/octet-stream" })
    fireEvent.change(fileInput(), { target: { files: [file] } })

    await waitFor(() => expect(importButton()).toBeEnabled())
    await userEvent.click(importButton())

    expect(onOpenChange).toHaveBeenCalledWith(false)
    await waitFor(() =>
      expect(
        http.requests.some((r) => r.method === "POST" && r.path === "/api/v1/networks/"),
      ).toBe(true),
    )
  })

  it("accepts an upload whose extension is uppercase", async () => {
    const { onOpenChange } = setup()
    const file = new File(["netcdf"], "BASE.NC", { type: "application/x-netcdf" })
    fireEvent.change(fileInput(), { target: { files: [file] } })

    await waitFor(() => expect(importButton()).toBeEnabled())
    await userEvent.click(importButton())

    expect(onOpenChange).toHaveBeenCalledWith(false)
    await waitFor(() =>
      expect(
        http.requests.some((r) => r.method === "POST" && r.path === "/api/v1/networks/"),
      ).toBe(true),
    )
  })

  it("rejects an unsupported file with a toast and never uploads it", async () => {
    const { onOpenChange } = setup()
    const file = new File(["plain"], "notes.txt", { type: "text/plain" })
    fireEvent.change(fileInput(), { target: { files: [file] } })

    await waitFor(() => expect(toast.error).toHaveBeenCalled())
    expect(importButton()).toBeDisabled()
    expect(http.requests.some((r) => r.method === "POST")).toBe(false)
    expect(onOpenChange).not.toHaveBeenCalled()
  })

  it("offers no local file tab on a server, where the filesystem is a container's", () => {
    setup()
    expect(screen.queryByRole("tab", { name: /local file/i })).not.toBeInTheDocument()
  })

  it("keeps Import disabled until a source is chosen", async () => {
    setup()
    expect(importButton()).toBeDisabled()

    await userEvent.click(screen.getByRole("tab", { name: /from url/i }))
    expect(importButton()).toBeDisabled()
    await userEvent.type(screen.getByLabelText(/url to network file/i), "https://example.org/grid.nc")
    expect(importButton()).toBeEnabled()
  })
})

/** In local mode a `.nc` file is a third source that copies nothing, the network points at the file in place. */
describe("UploadNetworkDialog in local mode", () => {
  const HOME = "/home/ada"

  const setupLocal = () => {
    http.route("/api/v1/version/", {
      version: "1.0.0",
      mode: "local",
      auth_enabled: false,
      runs_enabled: true,
    })
    http.route("/api/v1/projects/browse", (request) => {
      const asked = new URL(request.url).searchParams.get("path") ?? HOME
      return {
        path: asked,
        parent: null,
        entries: [{ name: "base.nc", path: `${HOME}/base.nc`, kind: "file", is_git_repo: false }],
      }
    })
    const onOpenChange = vi.fn()
    const Wrapper = wrapper(testQueryClient())
    render(
      <Wrapper>
        <AuthProvider>
          <UploadNetworkDialog open onOpenChange={onOpenChange} />
        </AuthProvider>
      </Wrapper>,
    )
    return { onOpenChange }
  }

  it("offers linking and URL import only — an upload would copy what is already on disk", async () => {
    setupLocal()
    expect(await screen.findByRole("tab", { name: /local file/i })).toHaveAttribute(
      "aria-selected",
      "true",
    )
    expect(screen.queryByRole("tab", { name: /upload file/i })).not.toBeInTheDocument()
  })

  it("says nothing about sharing, which local mode has no concept of", async () => {
    setupLocal()
    await userEvent.click(await screen.findByRole("tab", { name: /from url/i }))
    expect(screen.queryByText(/share/i)).not.toBeInTheDocument()
  })

  it("registers the picked file in place and closes on the answer", async () => {
    const { onOpenChange } = setupLocal()
    await userEvent.click(await screen.findByRole("tab", { name: /local file/i }))
    await userEvent.click(await screen.findByRole("button", { name: /base\.nc/ }))
    await userEvent.click(screen.getByRole("button", { name: /add network/i }))

    await waitFor(() => {
      const post = http.requests.find(
        (r) => r.method === "POST" && r.path === "/api/v1/networks/register",
      )
      expect(post?.body).toEqual({ path: `${HOME}/base.nc` })
    })
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
    // Registration is not an upload, nothing is sent to the import endpoints.
    expect(http.requests.some((r) => r.method === "POST" && r.path === "/api/v1/networks/")).toBe(
      false,
    )
  })

  it("keeps the add disabled until a file is picked", async () => {
    setupLocal()
    await userEvent.click(await screen.findByRole("tab", { name: /local file/i }))
    expect(screen.getByRole("button", { name: /add network/i })).toBeDisabled()
  })
})
