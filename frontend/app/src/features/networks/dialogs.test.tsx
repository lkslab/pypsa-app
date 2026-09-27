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
 *  check the GET (list) shape rather than this create response, `satisfies`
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
 * project), Import stays enabled. The dialog creates a project of its own,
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
    // The project is created, and only then imported into, never the other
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
    // The field's own `type="url"` validation would block a click-triggered
    // submit of this malformed value, so the form is submitted directly instead.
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

const HOME = "/home/ada"

/**
 * Local mode has no upload: a file on this machine is registered in place
 * through the filesystem picker, and the URL form is the second tab.
 */
describe("UploadNetworkDialog in local mode", () => {
  const setupLocal = (projectId: string | null = "p1") => {
    http.route("/api/v1/version/", { ...VERSION, mode: "local", auth_enabled: false, runs_enabled: true })
    http.route("/api/v1/projects/browse", (request) => {
      const asked = new URL(request.url).searchParams.get("path") ?? HOME
      return {
        path: asked,
        parent: asked === HOME ? "/home" : HOME,
        entries:
          asked === HOME
            ? [
                { name: "wf", path: `${HOME}/wf`, kind: "dir", is_git_repo: true },
                { name: "base.nc", path: `${HOME}/base.nc`, kind: "file", is_git_repo: false },
                { name: "grid.h5", path: `${HOME}/grid.h5`, kind: "file", is_git_repo: false },
              ]
            : [],
      }
    })
    const onOpenChange = vi.fn()
    const Wrapper = wrapper(testQueryClient())
    render(
      <Wrapper>
        <AuthProvider>
          <UploadNetworkDialog open onOpenChange={onOpenChange} projectId={projectId ?? undefined} />
          <LocationProbe />
        </AuthProvider>
      </Wrapper>,
    )
    return { onOpenChange }
  }

  const registerPosts = () =>
    http.requests.filter((r) => r.method === "POST" && r.path === "/api/v1/networks/register")
  const continueButton = () => screen.getByRole("button", { name: "Continue" })
  const importAll = () => screen.getByRole("button", { name: /^import \d+ networks?$/i })
  const nameFor = (file: string) => screen.getByRole("textbox", { name: `Name for ${file}` })

  /** Ticks the given files and moves on to the naming step. */
  const stage = async (...files: string[]) => {
    for (const file of files) {
      await userEvent.click(await screen.findByRole("option", { name: new RegExp(file.replace(".", "\\.")) }))
    }
    await userEvent.click(continueButton())
  }

  it("opens on the disk picker, with no upload tab since nothing is copied", async () => {
    setupLocal()
    expect(await screen.findByRole("option", { name: /base\.nc/ })).toBeInTheDocument()
    expect(screen.getByRole("tab", { name: /from disk/i })).toHaveAttribute("aria-selected", "true")
    expect(screen.queryByRole("tab", { name: /upload file/i })).not.toBeInTheDocument()
  })

  it("registers the picked file under the given project with its stem as the name, then closes", async () => {
    http.route("/api/v1/networks/register", { id: "n1" }, 201)
    const { onOpenChange } = setupLocal("p1")

    await stage("base.nc")
    expect(nameFor("base.nc")).toHaveValue("base")
    await userEvent.click(importAll())

    await waitFor(() =>
      expect(registerPosts().map((r) => r.body)).toEqual([
        { path: `${HOME}/base.nc`, project_id: "p1", name: "base" },
      ]),
    )
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
    expect(toast.success).toHaveBeenCalledTimes(1)
  })

  it("never registers a folder: Continue stays disabled with one highlighted", async () => {
    setupLocal()
    await userEvent.click(await screen.findByRole("option", { name: /wf/ }))
    expect(continueButton()).toBeDisabled()
    expect(registerPosts()).toEqual([])
  })

  it("names every file after its stem and shows where it comes from", async () => {
    setupLocal()
    await stage("base.nc", "grid.h5")

    expect(nameFor("base.nc")).toHaveValue("base")
    expect(nameFor("grid.h5")).toHaveValue("grid")
    expect(screen.getByText(`${HOME}/base.nc`)).toBeInTheDocument()
    expect(screen.getByText(`${HOME}/grid.h5`)).toBeInTheDocument()
  })

  it("imports the chosen files one request after another, each with its name", async () => {
    http.route("/api/v1/networks/register", { id: "n1" }, 201)
    const { onOpenChange } = setupLocal("p1")
    await stage("base.nc", "grid.h5")
    await userEvent.click(importAll())

    await waitFor(() =>
      expect(registerPosts().map((r) => r.body)).toEqual([
        { path: `${HOME}/base.nc`, project_id: "p1", name: "base" },
        { path: `${HOME}/grid.h5`, project_id: "p1", name: "grid" },
      ]),
    )
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
    expect(toast.success).toHaveBeenCalledWith("2 networks imported")
  })

  it("sends an edited name, and a blank one blocks the import", async () => {
    http.route("/api/v1/networks/register", { id: "n1" }, 201)
    setupLocal()
    await stage("base.nc")

    await userEvent.clear(nameFor("base.nc"))
    expect(importAll()).toBeDisabled()

    await userEvent.type(nameFor("base.nc"), "Scenario A")
    await userEvent.click(importAll())
    await waitFor(() => expect(registerPosts()[0]?.body).toMatchObject({ name: "Scenario A" }))
  })

  it("Remove drops a file from the batch", async () => {
    http.route("/api/v1/networks/register", { id: "n1" }, 201)
    setupLocal()
    await stage("base.nc", "grid.h5")

    await userEvent.click(screen.getByRole("button", { name: "Remove grid.h5" }))
    expect(screen.getByRole("button", { name: "Import 1 network" })).toBeInTheDocument()

    await userEvent.click(importAll())
    await waitFor(() => expect(registerPosts()).toHaveLength(1))
    expect(registerPosts()[0]?.body).toMatchObject({ path: `${HOME}/base.nc` })
  })

  it("a file that fails stays listed with its reason while the rest land, and can be retried alone", async () => {
    const { onOpenChange } = setupLocal()
    await stage("base.nc", "grid.h5")
    http.reply({ id: "n1" }, 201)
    http.reply({ detail: "grid.h5: not a network" }, 422)
    await userEvent.click(importAll())

    await screen.findByText("grid.h5: not a network")
    expect(registerPosts()).toHaveLength(2)
    expect(onOpenChange).not.toHaveBeenCalledWith(false)
    expect(toast.error).toHaveBeenCalledWith("1 of 2 networks failed to import")

    http.reply({ id: "n2" }, 201)
    await userEvent.click(screen.getByRole("button", { name: "Retry 1 failed" }))
    await waitFor(() => expect(registerPosts()).toHaveLength(3))
    expect(registerPosts()[2]?.body).toMatchObject({ path: `${HOME}/grid.h5`, name: "grid" })
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
  })

  it("with no project, creates one named after the first file, registers into it and navigates there", async () => {
    http.route("/api/v1/projects/", stemProject("base"), 201)
    http.route("/api/v1/networks/register", { id: "n1" }, 201)
    const { onOpenChange } = setupLocal(null)
    await stage("base.nc")
    await userEvent.click(importAll())

    await waitFor(() => {
      const post = http.requests.find((r) => r.method === "POST" && r.path === "/api/v1/projects/")
      expect(post?.body).toEqual({ name: "base" })
    })
    await waitFor(() =>
      expect(registerPosts().map((r) => r.body)).toEqual([
        { path: `${HOME}/base.nc`, project_id: "p9", name: "base" },
      ]),
    )
    await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("/projects/p9"))
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
  })

  it("Back returns to the picker", async () => {
    setupLocal()
    await stage("base.nc")
    await userEvent.click(screen.getByRole("button", { name: "Back" }))
    expect(await screen.findByRole("option", { name: /base\.nc/ })).toBeInTheDocument()
  })

  it("still imports from a URL on the second tab", async () => {
    const { onOpenChange } = setupLocal()
    await userEvent.click(await screen.findByRole("tab", { name: /from url/i }))
    await userEvent.type(screen.getByLabelText(/url to network file/i), "https://example.org/grid.nc")
    await userEvent.click(importButton())

    expect(onOpenChange).toHaveBeenCalledWith(false)
    await waitFor(() =>
      expect(
        http.requests.some((r) => r.method === "POST" && r.path === "/api/v1/networks/from-url"),
      ).toBe(true),
    )
  })

  it("says nothing about sharing, which local mode has no concept of", async () => {
    setupLocal()
    await userEvent.click(await screen.findByRole("tab", { name: /from url/i }))
    await userEvent.type(await screen.findByLabelText(/url to network file/i), "x")
    expect(screen.queryByText(/share/i)).not.toBeInTheDocument()
  })
})
