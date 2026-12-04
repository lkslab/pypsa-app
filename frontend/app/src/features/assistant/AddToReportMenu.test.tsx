/**
 * The "Add to report" menu: its target order, the append it posts, the toasts and the viewer gate.
 */
import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { ProjectContentsResponse, ReportResponse } from "@/lib/api/types"
import { useTabStore } from "@/workspace"
import {
  EMPTY_CONTENTS,
  PROJECT,
  renderApp,
  routeProject,
  stubFetch,
  toasts,
  type FetchStub,
} from "@/test/query-harness"
import { AddToReportMenu } from "./AddToReportMenu"

afterEach(() => {
  useTabStore.setState({ projects: {}, activeProjectId: null })
})

const BLOCK = '::chart{source="statistics" form="bar" caption="What is built"}'
const ID = (n: number) => `00000000-0000-4000-8000-00000000000${n}`

const ref = (n: number, name: string, updated: string) => ({
  id: ID(n),
  name,
  slug: name.toLowerCase(),
  network_paths: [],
  created_at: "2026-08-01T10:00:00Z",
  updated_at: updated,
})

const CONTENTS: ProjectContentsResponse = {
  ...EMPTY_CONTENTS,
  reports: [
    ref(1, "Alpha", "2026-08-01T10:00:00Z"),
    ref(2, "Bravo", "2026-08-03T10:00:00Z"),
    ref(3, "Charlie", "2026-08-02T10:00:00Z"),
    ref(4, "Delta", "2026-08-04T10:00:00Z"),
  ],
}

const reportResponse = (n: number, name: string): ReportResponse => ({
  id: ID(n),
  name,
  slug: name.toLowerCase(),
  markdown: BLOCK,
  created_at: "2026-08-04T10:00:00Z",
  updated_at: "2026-08-04T10:00:00Z",
  project_id: PROJECT.id,
  effective_role: "owner",
})

function openTabs(focusedId: string | null, otherIds: string[]) {
  const entry = (id: string) => ({
    key: `report:${id}`,
    desc: { kind: "report" as const, reportId: id, projectId: PROJECT.id },
    state: { fields: {}, scratch: {} },
  })
  const entries = [...(focusedId ? [focusedId] : []), ...otherIds].map(entry)
  useTabStore.setState({
    activeProjectId: PROJECT.id,
    projects: {
      [PROJECT.id]: {
        groups: [{ id: "g1", entries, activeKey: focusedId ? `report:${focusedId}` : null }],
        focusedGroupId: "g1",
      },
    },
  })
}

function mount(opts: { role?: "editor" | "viewer"; contents?: ProjectContentsResponse } = {}) {
  const http = stubFetch()
  routeProject(
    http,
    { ...PROJECT, effective_role: opts.role ?? "editor" },
    {
      contents: opts.contents ?? CONTENTS,
    },
  )
  renderApp(<AddToReportMenu projectId={PROJECT.id} block={BLOCK} />, { stub: http })
  return http
}

const appends = (http: FetchStub) => http.requests.filter((r) => r.path.endsWith("/append"))

async function openMenu() {
  const user = userEvent.setup()
  await user.click(await screen.findByRole("button", { name: "Add to report" }))
  return user
}

describe("AddToReportMenu", () => {
  it("lists the focused report first, then open tabs, then the rest by updated_at", async () => {
    // Focus Charlie, Alpha is open in a second tab, Bravo and Delta are not open.
    openTabs(ID(3), [ID(1)])
    mount()
    await openMenu()

    const items = await screen.findAllByRole("menuitem")
    expect(items.map((i) => i.textContent)).toEqual([
      "Charlie",
      "Alpha",
      "Delta",
      "Bravo",
      "Create report…",
    ])
  })

  it("shows Create report… alone for a project with no reports", async () => {
    mount({ contents: EMPTY_CONTENTS })
    await openMenu()

    const items = await screen.findAllByRole("menuitem")
    expect(items.map((i) => i.textContent)).toEqual(["Create report…"])
  })

  it("posts the block to the chosen report and toasts with Open", async () => {
    const http = mount()
    http.route(`/api/v1/reports/${ID(2)}/append` as const, {
      report: reportResponse(2, "Bravo"),
      appended: true,
    })
    const user = await openMenu()
    await user.click(await screen.findByRole("menuitem", { name: "Bravo" }))

    await waitFor(() => expect(toasts()).toHaveLength(1))
    expect(appends(http)[0]).toMatchObject({
      method: "POST",
      path: `/api/v1/reports/${ID(2)}/append` as const,
      body: { markdown: BLOCK },
    })
    expect(toasts()).toEqual([{ kind: "success", message: "Added to Bravo", action: "Open" }])
  })

  it("says Already in when nothing was appended", async () => {
    const http = mount()
    http.route(`/api/v1/reports/${ID(2)}/append` as const, {
      report: reportResponse(2, "Bravo"),
      appended: false,
    })
    const user = await openMenu()
    await user.click(await screen.findByRole("menuitem", { name: "Bravo" }))

    await waitFor(() => expect(toasts()).toHaveLength(1))
    expect(toasts()).toEqual([{ kind: "success", message: "Already in Bravo", action: "Open" }])
  })

  it("creates a report for Create report… and appends the block to it", async () => {
    const http = mount({ contents: EMPTY_CONTENTS })
    http.route("/api/v1/reports/", reportResponse(5, "New report"), 201)
    http.route(`/api/v1/reports/${ID(5)}/append` as const, {
      report: reportResponse(5, "New report"),
      appended: true,
    })
    const user = await openMenu()
    await user.click(await screen.findByRole("menuitem", { name: "Create report…" }))

    await waitFor(() => expect(appends(http)).toHaveLength(1))
    expect(
      http.requests.find((r) => r.method === "POST" && r.path === "/api/v1/reports/")?.body,
    ).toMatchObject({ name: "New report", project_id: PROJECT.id })
    await waitFor(() =>
      expect(toasts().at(-1)).toEqual({
        kind: "success",
        message: "Added to New report",
        action: "Open",
      }),
    )
  })

  it("disables the trigger while Create report… is still being created", async () => {
    const http = mount({ contents: EMPTY_CONTENTS })
    http.route("/api/v1/reports/", reportResponse(5, "New report"), 201)
    http.route(`/api/v1/reports/${ID(5)}/append` as const, {
      report: reportResponse(5, "New report"),
      appended: true,
    })
    const inner = globalThis.fetch
    let release = () => {}
    const gate = new Promise<void>((resolve) => (release = resolve))
    vi.stubGlobal("fetch", (input: Request | string, init?: RequestInit) => {
      const req = typeof input === "string" ? new Request(input, init) : input
      return req.method === "POST" && req.url.endsWith("/reports/")
        ? gate.then(() => inner(input, init))
        : inner(input, init)
    })
    const user = await openMenu()
    await user.click(await screen.findByRole("menuitem", { name: "Create report…" }))

    expect(screen.getByRole("button", { name: "Add to report" })).toBeDisabled()
    release()
    await waitFor(() => expect(appends(http)).toHaveLength(1))
  })

  it("renders nothing for a viewer", async () => {
    mount({ role: "viewer" })
    await waitFor(() => expect(screen.queryByRole("button")).not.toBeInTheDocument())
    expect(within(document.body).queryByRole("button", { name: "Add to report" })).toBeNull()
  })
})
