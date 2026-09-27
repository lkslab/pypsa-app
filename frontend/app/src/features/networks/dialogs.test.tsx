/**
 * The upload dialog's job is to hand a source to the import mutation and then
 * get out of the way. An import runs for minutes, so a dialog that waits for it
 * holds the whole UI hostage — the closing is the behaviour under test here.
 */
import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { useLocation } from "react-router"
import { toast } from "sonner"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { AuthProvider } from "@/stores/auth-provider"
import type { components } from "@/lib/api/schema"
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

function LocationProbe() {
  const { pathname } = useLocation()
  return <div data-testid="location">{pathname}</div>
}

/** A schema-complete project response, the stem-named project a no-`projectId`
 *  import creates for itself before importing into it. Routed with an explicit
 *  status regardless, since the harness's own schema check on this path would
 *  check the GET (list) shape rather than this create response — `satisfies`
 *  here is what keeps this fixture itself honest instead. */
const stemProject = (name: string) =>
  ({
    id: "p9",
    name,
    effective_role: "owner" as const,
    instance_visible: false,
    via_admin: false,
    path_missing: false,
    name_is_default: false,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  }) satisfies components["schemas"]["ProjectResponse"]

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
})

/**
 * With no `projectId` prop (e.g. reached from the palette with no active
 * project), Import stays enabled: the dialog creates a project of its own,
 * named after whatever names the source, and imports into that instead.
 */
describe("UploadNetworkDialog with no project", () => {
  const setupNoProject = () => {
    const onOpenChange = vi.fn()
    const Wrapper = wrapper(testQueryClient())
    render(
      <Wrapper>
        <UploadNetworkDialog open onOpenChange={onOpenChange} />
        <LocationProbe />
      </Wrapper>,
    )
    return { onOpenChange }
  }

  it("names the project after a picked file's stem, imports into it and navigates there", async () => {
    const { onOpenChange } = setupNoProject()
    http.route("/api/v1/projects/", stemProject("grid"), 201)
    const file = new File(["netcdf"], "grid.nc", { type: "application/x-netcdf" })
    fireEvent.change(fileInput(), { target: { files: [file] } })

    await waitFor(() => expect(importButton()).toBeEnabled())
    await userEvent.click(importButton())

    await waitFor(() => {
      const post = http.requests.find((r) => r.method === "POST" && r.path === "/api/v1/projects/")
      expect(post?.body).toEqual({ name: "grid" })
    })
    await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("/projects/p9"))
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
    await waitFor(() =>
      expect(
        http.requests.some((r) => r.method === "POST" && r.path === "/api/v1/networks/"),
      ).toBe(true),
    )
    // The project is created, and only then imported into — never the other
    // way around, which would have nothing to import into yet.
    const projectIdx = http.requests.findIndex((r) => r.method === "POST" && r.path === "/api/v1/projects/")
    const importIdx = http.requests.findIndex((r) => r.method === "POST" && r.path === "/api/v1/networks/")
    expect(importIdx).toBeGreaterThan(projectIdx)
  })

  it("names the project after a URL's last segment stem, dropping the extension", async () => {
    const { onOpenChange } = setupNoProject()
    http.route("/api/v1/projects/", stemProject("grid"), 201)
    await userEvent.click(screen.getByRole("tab", { name: /from url/i }))
    await userEvent.type(
      screen.getByLabelText(/url to network file/i),
      "https://example.org/data/grid.nc",
    )
    await userEvent.click(importButton())

    await waitFor(() => {
      const post = http.requests.find((r) => r.method === "POST" && r.path === "/api/v1/projects/")
      expect(post?.body).toEqual({ name: "grid" })
    })
    await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("/projects/p9"))
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
    await waitFor(() =>
      expect(
        http.requests.some((r) => r.method === "POST" && r.path === "/api/v1/networks/from-url"),
      ).toBe(true),
    )
    // Filed under the project the dialog just created for it, and only after
    // that project existed to be filed under.
    const projectIdx = http.requests.findIndex((r) => r.method === "POST" && r.path === "/api/v1/projects/")
    const importIdx = http.requests.findIndex(
      (r) => r.method === "POST" && r.path === "/api/v1/networks/from-url",
    )
    expect(importIdx).toBeGreaterThan(projectIdx)
    expect(http.requests[importIdx]?.body).toMatchObject({ project_id: "p9" })
  })

  it("leaves the project unnamed when a URL reduces to nothing but slashes", async () => {
    const { onOpenChange } = setupNoProject()
    http.route("/api/v1/projects/", stemProject("Untitled project 1"), 201)
    await userEvent.click(screen.getByRole("tab", { name: /from url/i }))
    const input = screen.getByLabelText(/url to network file/i)
    await userEvent.type(input, "///")
    // A real click on Import would trigger the field's own `type="url"`
    // constraint validation, which refuses to submit a malformed value like
    // this one — so the form is submitted directly, the same outcome a
    // browser reaches for any URL that parses but still reduces to nothing.
    fireEvent.submit(input.closest("form")!)

    await waitFor(() => {
      const post = http.requests.find((r) => r.method === "POST" && r.path === "/api/v1/projects/")
      expect(post?.body).toEqual({})
    })
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
  })

  it("leaves the project unnamed for a host-only URL, never naming it after the host", async () => {
    const { onOpenChange } = setupNoProject()
    http.route("/api/v1/projects/", stemProject("Untitled project 1"), 201)
    await userEvent.click(screen.getByRole("tab", { name: /from url/i }))
    await userEvent.type(screen.getByLabelText(/url to network file/i), "https://example.org")
    await userEvent.click(importButton())

    await waitFor(() => {
      const post = http.requests.find((r) => r.method === "POST" && r.path === "/api/v1/projects/")
      expect(post?.body).toEqual({})
    })
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
  })

  it("decodes a URL segment's percent-encoding for the project name", async () => {
    const { onOpenChange } = setupNoProject()
    http.route("/api/v1/projects/", stemProject("My Grid"), 201)
    await userEvent.click(screen.getByRole("tab", { name: /from url/i }))
    await userEvent.type(screen.getByLabelText(/url to network file/i), "https://example.org/My%20Grid.nc")
    await userEvent.click(importButton())

    await waitFor(() => {
      const post = http.requests.find((r) => r.method === "POST" && r.path === "/api/v1/projects/")
      expect(post?.body).toEqual({ name: "My Grid" })
    })
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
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
