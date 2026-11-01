import { describe, expect, it } from "vitest"
import type { RunResponse } from "@/lib/api/client"
import { pushFields, resolveLocation, resolveTab, tabHref, tabKey } from "./codec"
import { parseProjectTabs } from "./persistence"
import { allFields, KINDS, kindOf, type FieldName, type TabDescriptor } from "./kinds"
import type { TabEntry, TabKind } from "./types"

const run = (status: RunResponse["status"]): RunResponse => ({
  id: "r1",
  project_id: "p1",
  effective_role: "editor",
  backend: { id: "b1", name: "local", is_active: true },
  configfile: "config/test.yaml",
  workflow: "https://github.com/PyPSA/pypsa-eur",
  status,
  study_id: null,
  created_at: "2026-01-01T00:00:00Z",
  has_config_snapshot: false,
  cancelling: false,
  monitored: false,
  keep: [],
})

interface Sample {
  desc: TabDescriptor
  /** The id as it appears after the segment, for an encodeId check. */
  id: string
  entities: unknown[]
  /** Whether decodeId rejects a slash. */
  idKind: boolean
}

const SAMPLES: Record<keyof typeof KINDS, Sample> = {
  network: {
    desc: { kind: "network", path: "results/base.nc", projectId: "p1" },
    id: "results/base.nc",
    entities: [{ projectId: "p1", path: "results/base.nc" }],
    idKind: false,
  },
  report: { desc: { kind: "report", reportId: "rep1", projectId: "p1" }, id: "rep1", entities: ["rep1"], idKind: true },
  run: {
    desc: { kind: "run", runId: "r1", projectId: "p1" },
    id: "r1",
    entities: [run("COMPLETED"), run("RUNNING")],
    idKind: true,
  },
}

const kinds = Object.entries(KINDS) as [keyof typeof KINDS, TabKind][]

/** A value that differs from the field's default and is not empty. */
const nonDefault = (f: { default: string }) => (f.default === "1" ? "0" : "1x")

describe.each(kinds)("kind %s", (id, kind) => {
  const sample = SAMPLES[id]

  it("is registered under its own id", () => {
    expect(kind.id).toBe(id)
    expect(kind.isDescriptor(sample.desc)).toBe(true)
    expect(kind.isDescriptor({ kind: "other" })).toBe(false)
    expect(kind.isDescriptor(null)).toBe(false)
  })

  it("has unique field and section names", () => {
    const names = allFields(kind).map((f) => f.name)
    expect(new Set(names).size).toBe(names.length)
    const ids = kind.sections.map((s) => s.id)
    expect(new Set(ids).size).toBe(ids.length)
  })

  it("defaults to a declared section", () => {
    const ids = kind.sections.map((s) => s.id)
    for (const entity of sample.entities) expect(ids).toContain(kind.defaultSection(entity))
  })

  it("keys tabs stably", () => {
    expect(tabKey({ ...sample.desc })).toBe(tabKey(sample.desc))
  })

  it("encodes its id into the href", () => {
    expect(kind.encodeId(sample.desc)).toBe(sample.id)
    expect(tabHref(sample.desc)).toBe(`/projects/p1/${kind.segment}/${sample.id}`)
    expect(kind.decodeId(sample.id, "p1")).toEqual(sample.desc)
  })

  it("round-trips every field at a non-default value", () => {
    const fields = Object.fromEntries(allFields(kind).map((f) => [f.name, nonDefault(f)])) as Record<
      FieldName,
      string
    >
    const href = tabHref(sample.desc, fields)
    const [pathname, search] = href.split("?")
    const resolved = resolveTab(pathname, search)
    expect(resolved).toMatchObject({ desc: sample.desc, fields })
    for (const f of allFields(kind)) {
      const one = { [f.name]: nonDefault(f) } as Partial<Record<FieldName, string>>
      const [p, q] = tabHref(sample.desc, one).split("?")
      expect(resolveTab(p, q)?.fields[f.name as FieldName]).toBe(nonDefault(f))
    }
  })

  it("omits defaults and empties and reads absent fields as null", () => {
    const fields = Object.fromEntries(
      allFields(kind).flatMap((f, i) => [[f.name, i % 2 ? f.default : ""]]),
    ) as Record<FieldName, string>
    const href = tabHref(sample.desc, fields)
    expect(href).toBe(`/projects/p1/${kind.segment}/${sample.id}`)
    const resolved = resolveTab(href)
    for (const f of allFields(kind)) expect(resolved?.fields[f.name as FieldName]).toBeNull()
  })

  it("decodes a url under project A to a descriptor owned by A", () => {
    expect(kind.decodeId(sample.id, "A")).toEqual({ ...sample.desc, projectId: "A" })
    expect(resolveTab(`/projects/A/${kind.segment}/${sample.id}`)?.desc.projectId).toBe("A")
  })

  it("emits the descriptor's own project in its href", () => {
    expect(tabHref({ ...sample.desc, projectId: "B" })).toBe(`/projects/B/${kind.segment}/${sample.id}`)
  })

  it("rejects a descriptor without a string projectId", () => {
    const { projectId: _gone, ...bare } = sample.desc
    expect(kind.isDescriptor(bare)).toBe(false)
    expect(kind.isDescriptor({ ...sample.desc, projectId: 3 })).toBe(false)
  })

  it("rejects an empty id", () => {
    expect(kind.decodeId("", "p1")).toBeNull()
  })

  describe("persistence", () => {
    const fields = Object.fromEntries(
      allFields(kind).map((f) => [f.name, nonDefault(f)]),
    ) as TabEntry["state"]["fields"]
    const scratch = { [kind.sections[0].id]: { open: true } }
    const slice = (entries: unknown[]) => ({
      groups: [{ id: "g1", entries, activeKey: tabKey(sample.desc) }],
      focusedGroupId: "g1",
    })
    const good = {
      key: tabKey(sample.desc),
      desc: sample.desc,
      state: { fields, scratch },
    }
    const parsedEntries = (entries: unknown[]) => parseProjectTabs(slice(entries), "p1").groups[0].entries

    it("accepts a slice built from a round-tripped entry unchanged", () => {
      expect(parseProjectTabs(slice([good]), "p1")).toEqual(slice([good]))
    })

    it("drops an unknown kind", () => {
      expect(parsedEntries([{ ...good, desc: { kind: "nope" } }])).toEqual([])
    })

    it("drops a malformed descriptor", () => {
      expect(parsedEntries([{ ...good, desc: { kind: id } }])).toEqual([])
    })

    it("drops an entry whose projectId is missing or foreign", () => {
      const { projectId: _gone, ...bare } = sample.desc
      expect(parsedEntries([{ ...good, desc: bare }])).toEqual([])
      expect(parsedEntries([{ ...good, desc: { ...sample.desc, projectId: "other" } }])).toEqual([])
    })

    it("drops an undeclared field", () => {
      const [e] = parsedEntries([{ ...good, state: { fields: { ...fields, bogus: "x" }, scratch } }])
      expect(e.state.fields).toEqual(fields)
    })

    it("drops a scratch slot that is not a record and keeps one that is", () => {
      const id = kind.sections[0].id
      const [dropped] = parsedEntries([{ ...good, state: { fields, scratch: { [id]: "x" } } }])
      expect(dropped.state.scratch).toEqual({})
      const [kept] = parsedEntries([{ ...good, state: { fields, scratch: { [id]: { open: true } } } }])
      expect(kept.state.scratch).toEqual({ [id]: { open: true } })
    })

    it("drops an undeclared scratch slot", () => {
      const [e] = parsedEntries([{ ...good, state: { fields, scratch: { ...scratch, bogus: {} } } }])
      expect(e.state.scratch).toEqual(scratch)
    })

    it.skipIf(allFields(kind).length === 0)("removes a default-valued field and keeps the entry", () => {
      const first = allFields(kind)[0]
      const [e] = parsedEntries([
        {
          ...good,
          state: {
            fields: { ...fields, [first.name]: first.default },
            scratch,
          },
        },
      ])
      expect(e.key).toBe(good.key)
      expect(e.state.fields).not.toHaveProperty(first.name)
    })
  })

  if (sample.idKind) {
    it("rejects an id with a slash", () => {
      expect(kind.decodeId("a/b", "p1")).toBeNull()
      expect(kind.decodeId("a/b/", "p1")).toBeNull()
      expect(kind.decodeId("/", "p1")).toBeNull()
    })

    it("accepts one trailing slash", () => {
      expect(resolveTab(`/projects/p1/${kind.segment}/${sample.id}/`)?.desc).toEqual(sample.desc)
    })
  }
})

describe("registry", () => {
  it("keys tabs as kind:identity", () => {
    expect(tabKey({ kind: "network", path: "results/base.nc", projectId: "p1" })).toBe("network:results/base.nc")
    expect(tabKey({ kind: "report", reportId: "rep1", projectId: "p1" })).toBe("report:rep1")
    expect(tabKey({ kind: "run", runId: "r1", projectId: "p1" })).toBe("run:r1")
  })

  it("picks the run section from its status", () => {
    expect(KINDS.run.defaultSection(run("COMPLETED"))).toBe("overview")
    expect(KINDS.run.defaultSection(run("RUNNING"))).toBe("logs")
  })

  it("pushes history on the map fields only", () => {
    expect(pushFields(kindOf(SAMPLES.network.desc))).toEqual([
      "carrier",
      "size",
      "buscolor",
      "width",
      "branchcolor",
      "buscmap",
      "branchcmap",
      "flow",
      "pie",
      "split",
      "scale",
    ])
    expect(pushFields(kindOf(SAMPLES.run.desc))).toEqual([])
    expect(pushFields(kindOf(SAMPLES.report.desc))).toEqual([])
  })

  it("serializes a network href with several fields in a fixed order", () => {
    const href = tabHref({ kind: "network", path: "results/base.nc", projectId: "p1" }, {
      t: "2024-01-01T00:00:00Z",
      scale: "2",
      split: "1",
      pie: "0",
      buscolor: "carrier",
      size: "p_nom",
      carrier: "H2",
      section: "tables",
      row: "coal 1",
      component: "Generator",
    })
    expect(href).toBe(
      "/projects/p1/networks/results/base.nc?component=Generator&row=coal+1&section=tables&carrier=H2&size=p_nom&buscolor=carrier&pie=0&split=1&scale=2&t=2024-01-01T00%3A00%3A00Z",
    )
  })

  it("has unique segments", () => {
    const segments = kinds.map(([, k]) => k.segment)
    expect(new Set(segments).size).toBe(segments.length)
  })

  it("round-trips a network path with slashes and a percent sign", () => {
    const desc: TabDescriptor = { kind: "network", path: "a b/100%/c#d.nc", projectId: "p1" }
    const href = tabHref(desc)
    expect(href).toBe("/projects/p1/networks/a%20b/100%25/c%23d.nc")
    expect(resolveTab(href)?.desc).toEqual(desc)
  })

  it("leaves a malformed escape as typed", () => {
    expect(resolveTab("/projects/p1/networks/bad%E0%A4%A.nc")?.desc).toEqual({
      kind: "network",
      path: "bad%E0%A4%A.nc",
      projectId: "p1",
    })
  })

  it("does not resolve unknown segments or an empty id", () => {
    expect(resolveTab("/projects/p1/overview")).toBeNull()
    expect(resolveTab("/projects/p1/runs")).toBeNull()
    expect(resolveTab("/projects/p1/runs/a/b")).toBeNull()
    expect(resolveTab("/projects/p1/reports/a/b")).toBeNull()
  })

  it("drops the old view alias", () => {
    expect(resolveTab("/projects/p1/networks/n.nc", "view=tables")?.fields.section).toBeNull()
  })

  it("classifies locations", () => {
    expect(resolveLocation("/projects/p", "", "p")).toEqual({ status: "root" })
    expect(resolveLocation("/projects/p/", "", "p")).toEqual({ status: "root" })
    expect(resolveLocation("/projects/p/runs/r1", "section=logs", "p")).toMatchObject({
      status: "tab",
      tab: { desc: { kind: "run", runId: "r1", projectId: "p" } },
    })
    expect(resolveLocation("/projects/p/overview", "", "p")).toEqual({ status: "unknown" })
  })
})
