/**
 * The upload dialog's job is to hand a source to the import mutation and then
 * get out of the way. An import runs for minutes, so a dialog that waits for it
 * holds the whole UI hostage — the closing is the behaviour under test here.
 */
import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { toast } from "sonner"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { AuthProvider } from "@/stores/auth-provider"
import { VERSION, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { UploadNetworkDialog } from "./dialogs"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

// Pass the queue call straight through: the POST stays observable without the
// dialog waiting on a poll loop that has no backend to poll.
vi.mock("@/lib/api/tasks", () => ({
  runTask: vi.fn(async (queue: () => Promise<unknown>) => queue()),
}))

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

const PROJECT_ID = "p1"

const setup = () => {
  const onOpenChange = vi.fn()
  const Wrapper = wrapper(testQueryClient())
  render(
    <Wrapper>
      <UploadNetworkDialog open onOpenChange={onOpenChange} projectId={PROJECT_ID} />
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

  it("closes via Cancel without importing anything", async () => {
    const { onOpenChange } = setup()
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }))

    expect(onOpenChange).toHaveBeenCalledWith(false, expect.anything())
    expect(http.requests.some((r) => r.method === "POST")).toBe(false)
  })

  it("keeps Import disabled without a project, since every import needs one", async () => {
    const onOpenChange = vi.fn()
    const Wrapper = wrapper(testQueryClient())
    render(
      <Wrapper>
        <UploadNetworkDialog open onOpenChange={onOpenChange} />
      </Wrapper>,
    )
    await userEvent.click(screen.getByRole("tab", { name: /from url/i }))
    await userEvent.type(screen.getByLabelText(/url to network file/i), "https://example.org/grid.nc")

    expect(importButton()).toBeDisabled()
  })
})

/** Local mode has no upload or local tab now, Open from disk covers linking a file in place. */
describe("UploadNetworkDialog in local mode", () => {
  const setupLocal = () => {
    http.route("/api/v1/version/", { ...VERSION, mode: "local", auth_enabled: false, runs_enabled: true })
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

  it("renders no Local file tab, since Open from disk covers that now", async () => {
    setupLocal()
    await screen.findByLabelText(/url to network file/i)
    expect(screen.queryByRole("tab", { name: /local file/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("tab", { name: /upload file/i })).not.toBeInTheDocument()
  })

  it("points at Open from disk for a file already on this machine", async () => {
    setupLocal()
    expect(await screen.findByText(/for a file on this machine use open/i)).toBeInTheDocument()
  })

  it("says nothing about sharing, which local mode has no concept of", async () => {
    setupLocal()
    await userEvent.type(await screen.findByLabelText(/url to network file/i), "x")
    expect(screen.queryByText(/share/i)).not.toBeInTheDocument()
  })
})
