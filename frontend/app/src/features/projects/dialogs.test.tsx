/**
 * Both project dialogs read the project by id, so both have a window before it
 * arrives. What is pinned here is that neither offers anything in that window.
 * A delete with no name to type is an ungated delete, and a form seeded from a
 * missing project would freeze empty values over the real ones.
 *
 * The local-mode dialogs are here too. Their subject is a directory of the user's,
 * so the path they send and the delete's wording about it matter.
 */
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { components } from "@/lib/api/schema"
import { AuthProvider } from "@/stores/auth-provider"
import { useFileChooserStore } from "@/stores/file-chooser"
import {
  VERSION,
  stubFetch,
  testQueryClient,
  wrapper,
  type FetchStub,
  type RecordedRequest,
} from "@/test/query-harness"
import { DeleteProjectDialog, EditProjectDialog, OpenLocalDialog } from "./dialogs"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const PROJECT_ID = "22222222-2222-2222-2222-222222222222"

/** Every request hangs, which holds the dialogs in their loading state. */
const stallFetch = () => vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>(() => {})))

beforeEach(() => {
  stallFetch()
  useFileChooserStore.setState({ lastDir: undefined })
})

const renderDialog = (ui: React.ReactNode) => {
  const Wrapper = wrapper(testQueryClient())
  render(
    <Wrapper>
      <AuthProvider>{ui}</AuthProvider>
    </Wrapper>,
  )
}

describe("project dialogs while the project is still loading", () => {
  it("keeps the delete gated, since there is no name to type yet", async () => {
    renderDialog(<DeleteProjectDialog projectId={PROJECT_ID} onOpenChange={vi.fn()} />)
    expect(await screen.findByRole("button", { name: "Delete project" })).toBeDisabled()
  })

  it("holds the edit form back rather than seeding it from nothing", async () => {
    renderDialog(<EditProjectDialog projectId={PROJECT_ID} open onOpenChange={vi.fn()} />)
    await screen.findByText("Project settings")
    expect(screen.queryByLabelText("Name")).not.toBeInTheDocument()
  })
})

describe("EditProjectDialog", () => {
  it("offers the instance-visible switch to an owner on a server", async () => {
    const http = stubFetch()
    http.route("/api/v1/version/", VERSION)
    http.route(`/api/v1/projects/${PROJECT_ID}`, { ...PROJECT, effective_role: "owner" })
    renderDialog(<EditProjectDialog projectId={PROJECT_ID} open onOpenChange={vi.fn()} />)

    expect(
      await screen.findByRole("switch", { name: "Visible to everyone on this instance" }),
    ).toBeInTheDocument()
  })

  it("offers no instance-visible switch in local mode, since there is no one to share with", async () => {
    const http = stubFetch()
    http.route("/api/v1/version/", {
      ...VERSION,
      mode: "local",
      auth_enabled: false,
      runs_enabled: true,
      // The real backend always answers both sharing flags false in local mode.
      sharing: { instance_visible: false, member_lookup: false },
    })
    http.route(`/api/v1/projects/${PROJECT_ID}`, {
      ...PROJECT,
      path: "/home/ada/wf",
      path_missing: false,
      name_is_default: false,
    })
    renderDialog(<EditProjectDialog projectId={PROJECT_ID} open onOpenChange={vi.fn()} />)

    await screen.findByLabelText("Name")
    expect(
      screen.queryByRole("switch", { name: "Visible to everyone on this instance" }),
    ).not.toBeInTheDocument()
  })

  it("selects the name field's text on mount, so typing replaces it", async () => {
    const http = stubFetch()
    http.route("/api/v1/version/", VERSION)
    http.route(`/api/v1/projects/${PROJECT_ID}`, { ...PROJECT, effective_role: "owner", name: "Untitled project 1" })
    renderDialog(<EditProjectDialog projectId={PROJECT_ID} open onOpenChange={vi.fn()} />)

    const input = await screen.findByLabelText("Name")
    await waitFor(() => expect(input).toHaveFocus())
    await userEvent.keyboard("Nordics 2040")

    expect(input).toHaveValue("Nordics 2040")
  })

  it("does not re-select the name field's text on a later focus, only the first", async () => {
    const selectSpy = vi.spyOn(HTMLInputElement.prototype, "select")
    const http = stubFetch()
    http.route("/api/v1/version/", VERSION)
    http.route(`/api/v1/projects/${PROJECT_ID}`, { ...PROJECT, effective_role: "owner", name: "Nordics" })
    renderDialog(<EditProjectDialog projectId={PROJECT_ID} open onOpenChange={vi.fn()} />)

    const input = await screen.findByLabelText("Name")
    await waitFor(() => expect(input).toHaveFocus())
    expect(selectSpy).toHaveBeenCalledTimes(1)

    // Tabbing to Description and back refocuses the name field - a naive
    // select-on-every-focus would re-select the whole field here, so a stray
    // keystroke would wipe it instead of inserting at the caret.
    await userEvent.tab()
    await userEvent.tab({ shift: true })
    expect(input).toHaveFocus()
    expect(selectSpy).toHaveBeenCalledTimes(1)

    selectSpy.mockRestore()
  })

  it("enables rename for an owner and sends the new name", async () => {
    const http = stubFetch()
    http.route("/api/v1/version/", VERSION)
    http.route(`/api/v1/projects/${PROJECT_ID}`, { ...PROJECT, effective_role: "owner" })
    const onOpenChange = vi.fn()
    renderDialog(<EditProjectDialog projectId={PROJECT_ID} open onOpenChange={onOpenChange} />)

    const input = await screen.findByLabelText("Name")
    expect(input).toBeEnabled()
    await userEvent.clear(input)
    await userEvent.type(input, "  Nordics 2040  ")
    await userEvent.click(screen.getByRole("button", { name: "Save" }))

    await waitFor(() => {
      const patch = http.requests.find((r) => r.method === "PATCH")
      expect(patch?.body).toMatchObject({ name: "Nordics 2040" })
    })
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
  })
})

const HOME = "/home/ada"

// A create/register response routed with an explicit status regardless, since
// the harness's own schema check on "/api/v1/projects/" would check the GET
// (list) shape rather than this one, `satisfies` is what keeps this fixture
// itself honest instead.
const PROJECT = {
  id: PROJECT_ID,
  name: "wf",
  description: null,
  effective_role: "owner" as const,
  instance_visible: false,
  via_admin: false,
  path_missing: false,
  name_is_default: false,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
} satisfies components["schemas"]["ProjectResponse"]

/** A local-mode app with a browsable home directory holding one checkout,
 *  plus base.nc and any `extraFiles` named. */
const localSetup = (extraFiles: string[] = []): FetchStub => {
  const http = stubFetch()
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
              ...extraFiles.map((name) => ({
                name,
                path: `${HOME}/${name}`,
                kind: "file" as const,
                is_git_repo: false,
              })),
            ]
          : [],
    }
  })
  return http
}

/** ~n sibling folders, enough that an uncontained list dwarfs the dialog. */
const manyDirs = (n: number) =>
  Array.from({ length: n }, (_, i) => {
    const name = `folder-${String(i).padStart(4, "0")}`
    return { name, path: `${HOME}/${name}`, kind: "dir" as const, is_git_repo: false }
  })

const registerPost = (http: FetchStub) =>
  http.requests.find((r) => r.method === "POST" && r.path === "/api/v1/projects/register")

const registerNetworkPost = (http: FetchStub) =>
  http.requests.find((r) => r.method === "POST" && r.path === "/api/v1/networks/register")

describe("OpenLocalDialog", () => {
  it("registers a picked folder as a project and closes", async () => {
    const http = localSetup()
    const onOpenChange = vi.fn()
    http.route(`/api/v1/projects/register`, PROJECT)
    renderDialog(<OpenLocalDialog open onOpenChange={onOpenChange} />)

    await userEvent.click(await screen.findByRole("option", { name: /wf/ }))
    await userEvent.click(screen.getByRole("button", { name: /^open$/i }))

    await waitFor(() => expect(registerPost(http)?.body).toEqual({ path: `${HOME}/wf` }))
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
  })

  it("creates a project named after a picked .nc file's stem, then registers into it", async () => {
    const http = localSetup()
    const onOpenChange = vi.fn()
    http.route("/api/v1/projects/", { ...PROJECT, id: "p9", name: "base" }, 201)
    // A minimal, schema-incomplete stub: kept on the explicit-status overload
    // (skipping the check) rather than padding it out to a full NetworkResponse
    // this test has no use for.
    http.route(`/api/v1/networks/register`, { id: "n1" }, 201)
    renderDialog(<OpenLocalDialog open onOpenChange={onOpenChange} />)

    await userEvent.click(await screen.findByRole("option", { name: /base\.nc/ }))
    await userEvent.click(screen.getByRole("button", { name: /^open$/i }))

    await waitFor(() => {
      const post = http.requests.find((r) => r.method === "POST" && r.path === "/api/v1/projects/")
      expect(post?.body).toEqual({ name: "base" })
    })
    await waitFor(() =>
      expect(registerNetworkPost(http)?.body).toEqual({ path: `${HOME}/base.nc`, project_id: "p9" }),
    )
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
    expect(registerPost(http)).toBeUndefined()
  })

  it("retries the register after a failure without making a second project", async () => {
    const http = localSetup()
    const onOpenChange = vi.fn()
    http.route("/api/v1/projects/", { ...PROJECT, id: "p9", name: "base" }, 201)
    http.route("/api/v1/networks/register", { detail: "boom" }, 500)
    renderDialog(<OpenLocalDialog open onOpenChange={onOpenChange} />)

    await userEvent.click(await screen.findByRole("option", { name: /base\.nc/ }))
    await userEvent.click(screen.getByRole("button", { name: /^open$/i }))

    // The first register fails, so the dialog stays open rather than closing.
    await waitFor(() => expect(registerNetworkPost(http)).toBeDefined())
    expect(onOpenChange).not.toHaveBeenCalled()

    // Retry, this time the register succeeds.
    http.route("/api/v1/networks/register", { id: "n1" }, 201)
    await userEvent.click(screen.getByRole("button", { name: /^open$/i }))

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
    expect(
      http.requests.filter((r) => r.method === "POST" && r.path === "/api/v1/projects/"),
    ).toHaveLength(1)
    const registers = http.requests.filter(
      (r) => r.method === "POST" && r.path === "/api/v1/networks/register",
    )
    expect(registers).toHaveLength(2)
    expect(registers[1]?.body).toEqual({ path: `${HOME}/base.nc`, project_id: "p9" })
  })

  it("makes a fresh stem project for a different file, rather than reusing the first file's", async () => {
    const http = localSetup(["other.nc"])
    const onOpenChange = vi.fn()
    http.route(
      "/api/v1/projects/",
      (request: RecordedRequest) => {
        const name = (request.body as { name: string }).name
        return { ...PROJECT, id: name === "base" ? "p9" : "p10", name }
      },
      201,
    )
    http.route("/api/v1/networks/register", { id: "n1" }, 201)
    renderDialog(<OpenLocalDialog open onOpenChange={onOpenChange} />)

    await userEvent.click(await screen.findByRole("option", { name: /base\.nc/ }))
    await userEvent.click(screen.getByRole("button", { name: /^open$/i }))
    await waitFor(() =>
      expect(registerNetworkPost(http)?.body).toEqual({ path: `${HOME}/base.nc`, project_id: "p9" }),
    )

    // A different file, picked in the same dialog instance.
    await userEvent.click(screen.getByRole("option", { name: /other\.nc/ }))
    await userEvent.click(screen.getByRole("button", { name: /^open$/i }))

    await waitFor(() => {
      const registers = http.requests.filter(
        (r) => r.method === "POST" && r.path === "/api/v1/networks/register",
      )
      expect(registers).toHaveLength(2)
      expect(registers[1]?.body).toEqual({ path: `${HOME}/other.nc`, project_id: "p10" })
    })
    expect(
      http.requests.filter((r) => r.method === "POST" && r.path === "/api/v1/projects/"),
    ).toHaveLength(2)
  })

  it("closes via Cancel without registering anything", async () => {
    const http = localSetup()
    const onOpenChange = vi.fn()
    renderDialog(<OpenLocalDialog open onOpenChange={onOpenChange} />)

    await userEvent.click(await screen.findByRole("button", { name: "Cancel" }))

    expect(onOpenChange).toHaveBeenCalledWith(false, expect.anything())
    expect(registerPost(http)).toBeUndefined()
    expect(registerNetworkPost(http)).toBeUndefined()
  })
})

// The height-constraint chain (issue #155) is the FileChooser's own concern,
// exercised through OpenLocalDialog which still mounts it.
it("keeps the height constraint chain from the dialog down to the file list", async () => {
  const http = localSetup()
  http.route("/api/v1/projects/browse", () => ({
    path: HOME,
    parent: "/home",
    entries: manyDirs(300),
  }))
  renderDialog(<OpenLocalDialog open onOpenChange={vi.fn()} />)

  const list = await screen.findByRole("listbox", { name: "Files" })
  const dialog = screen.getByRole("dialog")
  for (let el: HTMLElement | null = list; el && el !== dialog; el = el.parentElement) {
    if (!el.classList.contains("flex-1")) continue
    expect(
      el.parentElement?.classList.contains("flex"),
      `flex-1 element (class="${el.className}") sits in a non-flex parent, breaking the height chain`,
    ).toBe(true)
  }
})

/** A registered project's directory belongs to the user, so the confirm must promise it forgets the project and leaves the directory untouched. */
describe("DeleteProjectDialog on a registered project", () => {
  let onDeleteOpenChange: ReturnType<typeof vi.fn<(open: boolean) => void>>

  const renderDelete = async (path: string | null) => {
    const http = stubFetch()
    http.route("/api/v1/version/", { ...VERSION, mode: "local", auth_enabled: false, runs_enabled: true })
    http.route(`/api/v1/projects/${PROJECT_ID}`, { ...PROJECT, path, path_missing: false })
    http.route(`/api/v1/projects/${PROJECT_ID}/contents`, {
      networks: [],
      runs: [],
      reports: [],
      sessions: [],
    })
    onDeleteOpenChange = vi.fn<(open: boolean) => void>()
    renderDialog(<DeleteProjectDialog projectId={PROJECT_ID} onOpenChange={onDeleteOpenChange} />)
    return within(await screen.findByRole("alertdialog"))
  }

  it("unregisters rather than deletes, and says the directory stays", async () => {
    const dialog = await renderDelete(`${HOME}/wf`)
    expect(await dialog.findByText(/unregister project\?/i)).toBeInTheDocument()
    expect(dialog.getByRole("button", { name: /unregister project/i })).toBeInTheDocument()
    expect(dialog.getByRole("button", { name: "Keep project" })).toBeInTheDocument()
    expect(dialog.getByText(new RegExp(`${HOME}/wf`))).toBeInTheDocument()
    expect(dialog.queryByText(/permanently deleted/i)).not.toBeInTheDocument()
  })

  it("stays open until the delete lands", async () => {
    const dialog = await renderDelete(null)
    await dialog.findByText(/delete project\?/i)
    // The project is on screen, so from here every request is the delete itself.
    stallFetch()
    await userEvent.type(dialog.getByRole("textbox"), PROJECT.name)

    const confirm = dialog.getByRole("button", { name: "Delete project" })
    await waitFor(() => expect(confirm).toBeEnabled())
    await userEvent.click(confirm)

    // The DELETE never answers here, so the dialog has nothing to close on yet.
    await waitFor(() => expect(confirm).toBeDisabled())
    expect(dialog.getByRole("button", { name: "Keep project" })).toBeDisabled()
    expect(onDeleteOpenChange).not.toHaveBeenCalled()
  })

  it("still threatens a provisioned project, which the app does own", async () => {
    const dialog = await renderDelete(null)
    expect(await dialog.findByText(/delete project\?/i)).toBeInTheDocument()
    expect(dialog.getByText(/permanently deleted/i)).toBeInTheDocument()
  })
})
