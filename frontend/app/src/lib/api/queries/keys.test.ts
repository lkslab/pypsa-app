/**
 * Two kinds of check on the cache keys. The structural half reads the sources
 * of `lib/api/queries/*.ts`: roots stay disjoint across files, every key a
 * mutation stales is one a read can sit under, and no factory is dead. The
 * pinned half asserts the shapes a refactor could silently move.
 */
import { readdirSync, readFileSync } from "node:fs"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"
import { hashKey } from "@tanstack/react-query"
import { describe, expect, it } from "vitest"
import type { ChartDefinition } from "@/lib/api/types"
import { adminKeys } from "./admin"
import { agentKeys } from "./agent"
import { authKeys } from "./auth"
import { boardKeys } from "./boards"
import { chartKeys } from "./charts"
import { feedbackKeys } from "./feedback"
import { settingsKeys } from "./settings"
import { meKeys } from "./me"
import { networkKeys, type MapValuesKey } from "./networks"
import { projectKeys } from "./projects"
import { reportKeys } from "./reports"
import { runKeys } from "./runs"

describe("keys", () => {
  it("pins the admin, agent, feedback, settings and auth keys", () => {
    expect(adminKeys.runs()).toEqual(["admin", "runs"])
    expect(adminKeys.runList({ limit: 5 })).toEqual(["admin", "runs", { limit: 5 }])
    expect(adminKeys.users()).toEqual(["admin", "users"])
    expect(adminKeys.backends()).toEqual(["admin", "backends"])
    expect(adminKeys.sessions()).toEqual(["admin", "sessions"])
    expect(adminKeys.sessionList({ limit: 5 })).toEqual(["admin", "sessions", { limit: 5 }])
    expect(adminKeys.projectList({ limit: 5 })).toEqual(["admin", "projects", { limit: 5 }])
    expect(adminKeys.usage("2026-12")).toEqual(["admin", "usage", "2026-12"])
    expect(meKeys.wallet()).toEqual(["me", "wallet"])
    expect(meKeys.usage(null)).toEqual(["me", "usage", null])
    expect(feedbackKeys.list({ limit: 5 })).toEqual(["feedback", { limit: 5 }])
    expect(agentKeys.sessions()).toEqual(["agent-sessions"])
    expect(agentKeys.sessionList(undefined)).toEqual(["agent-sessions", null])
    expect(agentKeys.sessionList("q")).toEqual(["agent-sessions", "q"])
    expect(agentKeys.session("s1")).toEqual(["agent-session", "s1"])
    expect(settingsKeys.instance()).toEqual(["settings", "instance"])
    expect(settingsKeys.agentModels()).toEqual(["settings", "agent-models"])
    expect(authKeys.version()).toEqual(["auth", "version"])
  })

  it("keys a board under its project, scope kind and scope id", () => {
    expect(boardKeys.all("p1")).toEqual(["boards", "p1"])
    expect(boardKeys.scope("p1", "network", "n1")).toEqual(["boards", "p1", "network", "n1"])
    expect(boardKeys.board("p1", "network", "n1", "v1")).toEqual([
      "boards",
      "p1",
      "network",
      "n1",
      "v1",
    ])
    expect(boardKeys.board("p1", "network", "n1", null)).toEqual([
      "boards",
      "p1",
      "network",
      "n1",
      null,
    ])
  })

  it("keeps the session view off the session-list prefix", () => {
    expect(agentKeys.session("s1")[0]).not.toBe(agentKeys.sessions()[0])
  })

  it("keys every network read under one version of one record", () => {
    expect(networkKeys.list("p1")).toEqual(["project-networks", "p1"])
    expect(networkKeys.project("p1")).toEqual(["network-data", "p1"])
    expect(networkKeys.data("p1", "a/b.record", "v1")).toEqual([
      "network-data",
      "p1",
      "a/b.record",
      "v1",
    ])
    expect(networkKeys.detail("p1", "a/b.record", "v1")).toEqual([
      "network-data",
      "p1",
      "a/b.record",
      "v1",
      "detail",
    ])
    expect(networkKeys.components("p1", "n1", "v1", "generators", { limit: 10 })).toEqual([
      "network-data",
      "p1",
      "n1",
      "v1",
      "components",
      "generators",
      { limit: 10 },
    ])
    expect(networkKeys.mapGeo("p1", "n1", "v1", "AC")).toEqual([
      "network-data",
      "p1",
      "n1",
      "v1",
      "map-geo",
      "AC",
    ])
    expect(networkKeys.mapGeo("p1", "n1", null, undefined)).toEqual([
      "network-data",
      "p1",
      "n1",
      null,
      "map-geo",
      "",
    ])
    expect(networkKeys.mapSnapshots("p1", "n1", "v1")).toEqual([
      "network-data",
      "p1",
      "n1",
      "v1",
      "map-snapshots",
    ])
    expect(networkKeys.mapSources("p1", "n1", "v1", "AC")).toEqual([
      "network-data",
      "p1",
      "n1",
      "v1",
      "map-sources",
      "AC",
    ])
  })

  it("moves every read of a record to a new key when its version moves", () => {
    expect(hashKey(networkKeys.detail("p1", "n1", "v1"))).not.toBe(
      hashKey(networkKeys.detail("p1", "n1", "v2")),
    )
    expect(networkKeys.detail("p1", "n1", "v1").slice(0, 2)).toEqual(networkKeys.project("p1"))
  })

  it("keeps the project roots disjoint and nested as the invalidations expect", () => {
    expect(projectKeys.lists()).toEqual(["projects"])
    expect(projectKeys.list({ limit: 5 })).toEqual(["projects", { limit: 5 }])
    expect(projectKeys.root()).toEqual(["project"])
    expect(projectKeys.detail("p1")).toEqual(["project", "p1"])
    expect(projectKeys.contents("p1")).toEqual(["project", "p1", "contents"])
    expect(projectKeys.workdir("p1", "a")).toEqual(["project", "p1", "workdir", "a"])
    expect(projectKeys.workdirRoot("p1")).toEqual(["project", "p1", "workdir"])
    expect(projectKeys.members("p1")).toEqual(["project", "p1", "members"])
    expect(projectKeys.memberLookup("p1", "al")).toEqual([
      "project",
      "p1",
      "members",
      "lookup",
      "al",
    ])
    expect(projectKeys.fsBrowse("/x")).toEqual(["fs-browse", "/x"])
  })

  it("pins the run keys, the config under its run", () => {
    expect(runKeys.lists()).toEqual(["runs"])
    expect(runKeys.list({ limit: 5 })).toEqual(["runs", { limit: 5 }])
    expect(runKeys.detail("r1")).toEqual(["run", "r1"])
    expect(runKeys.jobs("r1")).toEqual(["run", "r1", "jobs"])
    expect(runKeys.config("r1")).toEqual(["run", "r1", "config"])
    expect(runKeys.configDeviations("r1")).toEqual(["run", "r1", "config-deviations"])
  })

  it("pins the report keys, the project's list under the lists root", () => {
    expect(reportKeys.lists()).toEqual(["reports"])
    expect(reportKeys.list("p1")).toEqual(["reports", "p1"])
    expect(reportKeys.detail("r1")).toEqual(["report", "r1"])
  })

  it("keys map values on one params object under the record's prefix, hashed by sorted keys", () => {
    const params: MapValuesKey = {
      projectId: "p1",
      path: "n1",
      version: "v1",
      carrier: "AC",
      target: "bus",
      source: { ref: "s:optimal_capacity", kind: "statistic" },
      step: "D",
      window: { start: "a", end: "b" },
    }
    expect(networkKeys.mapValues(params)).toEqual([
      "network-data",
      "p1",
      "n1",
      "v1",
      "map-values",
      params,
    ])
    const reordered: MapValuesKey = {
      window: { end: "b", start: "a" },
      step: "D",
      source: { kind: "statistic", ref: "s:optimal_capacity" },
      target: "bus",
      carrier: "AC",
      version: "v1",
      path: "n1",
      projectId: "p1",
    }
    expect(hashKey(networkKeys.mapValues(reordered))).toBe(hashKey(networkKeys.mapValues(params)))
    expect(hashKey(networkKeys.mapValues({ ...params, step: "W" }))).not.toBe(
      hashKey(networkKeys.mapValues(params)),
    )
  })

  it("keys a chart render on the request body, hashed by sorted keys", () => {
    const a: ChartDefinition = {
      source: "sankey",
      form: "sankey",
      query: { threshold: 0.01 },
      networks: ["a.record"],
    }
    const b: ChartDefinition = {
      networks: ["a.record"],
      query: { threshold: 0.01 },
      form: "sankey",
      source: "sankey",
    }
    expect(chartKeys.render("p1", a)).toEqual(["chart-render", "p1", a])
    expect(chartKeys.render("p1", null)).toEqual(["chart-render", "p1", null])
    expect(chartKeys.render("p1", a, "v2")).toEqual(["chart-render", "p1", a, "v2"])
    expect(hashKey(chartKeys.render("p1", a))).toBe(hashKey(chartKeys.render("p1", b)))
    expect(hashKey(chartKeys.render("p1", a))).not.toBe(
      hashKey(chartKeys.render("p1", { ...a, networks: ["b.record"] })),
    )
  })
})

/** One `<domain>Keys` factory: its tokens are the key's leading literals, a `null` for each argument. */
interface Factory {
  id: string
  file: string
  tokens: (string | null)[]
  /** The literal the body starts with, when it starts with one. */
  root: string | null
  /** Where the definition sits in its file, to tell its own text from a use. */
  span: [number, number]
}

function stripComments(src: string): string {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, (m) => m.replace(/[^\n]/g, " "))
    .replace(/(^|[^:"'`])\/\/.*$/gm, "$1")
}

/** The top-level comma-separated elements of the array literal that opens a factory body. */
function elementsOf(body: string): string[] {
  const start = body.indexOf("[")
  const out: string[] = []
  let depth = 0
  let quote: string | null = null
  let current = ""
  for (let i = start + 1; i < body.length; i++) {
    const c = body[i]
    if (quote) {
      current += c
      if (c === quote) quote = null
      continue
    }
    if (c === '"' || c === "'" || c === "`") quote = c
    else if (c === "[" || c === "(" || c === "{") depth++
    else if ((c === "]" || c === ")" || c === "}") && depth > 0) depth--
    else if (c === "]") break
    else if (c === "," && depth === 0) {
      out.push(current.trim())
      current = ""
      continue
    }
    current += c
  }
  if (current.trim()) out.push(current.trim())
  return out
}

/** Every `export const <x>Keys = { name: (...) => [...] }` factory in the given sources. */
export function parseFactories(sources: Record<string, string>): Factory[] {
  const raw: {
    id: string
    file: string
    elements: string[]
    span: [number, number]
  }[] = []
  for (const [file, text] of Object.entries(sources)) {
    const src = stripComments(text)
    for (const obj of src.matchAll(/export const (\w+Keys) = \{\n([\s\S]*?)\n\}/g)) {
      const bodyStart = obj.index! + obj[0].indexOf("{\n") + 2
      const heads = [...obj[2].matchAll(/^ {2}(\w+): /gm)]
      heads.forEach((h, i) => {
        const from = bodyStart + h.index!
        const to =
          i + 1 < heads.length ? bodyStart + heads[i + 1].index! : bodyStart + obj[2].length
        raw.push({
          id: `${obj[1]}.${h[1]}`,
          file,
          elements: elementsOf(src.slice(from, to)),
          span: [from, to],
        })
      })
    }
  }
  const byId = new Map(raw.map((r) => [r.id, r]))
  const tokensOf = (id: string, seen = new Set<string>()): (string | null)[] => {
    const r = byId.get(id)
    if (!r || seen.has(id)) return []
    seen.add(id)
    return r.elements.flatMap((e) => {
      const literal = /^"([^"]*)"$/.exec(e)
      if (literal) return [literal[1]]
      const spread = /^\.\.\.(\w+Keys\.\w+)\(/.exec(e)
      return spread ? tokensOf(spread[1], seen) : [null]
    })
  }
  return raw.map((r) => ({
    id: r.id,
    file: r.file,
    tokens: tokensOf(r.id),
    root: /^"([^"]*)"$/.exec(r.elements[0] ?? "")?.[1] ?? null,
    span: r.span,
  }))
}

/** Which files own each root literal. */
export function rootOwners(factories: Factory[]): Map<string, Set<string>> {
  const owners = new Map<string, Set<string>>()
  for (const f of factories) {
    if (f.root === null) continue
    owners.set(f.root, (owners.get(f.root) ?? new Set()).add(f.file))
  }
  return owners
}

const USES = /\b(\w+Keys\.\w+)\(/g

/** Factory ids named inside `queryKey:` (readers) and inside a cache write or invalidation (writers). */
export function usesOf(sources: Record<string, string>): {
  readers: Set<string>
  writers: Set<string>
} {
  const readers = new Set<string>()
  const writers = new Set<string>()
  for (const text of Object.values(sources)) {
    const src = stripComments(text)
    for (const m of src.matchAll(/queryKey:\s*(?:\[\.\.\.)?(\w+Keys\.\w+)\(/g)) {
      // `queryKey:` inside an invalidation call is that call's filter, a write, not a read.
      const before = src.slice(Math.max(0, m.index! - 80), m.index!)
      const write =
        /(?:invalidateQueries|resetQueries|removeQueries|cancelQueries|setQueriesData)\(\s*\{[^{}]*$/.test(
          before,
        )
      ;(write ? writers : readers).add(m[1])
    }
    for (const m of src.matchAll(
      /(?:setQueryData|getQueryData)(?:<[^()]*?>)?\(\s*(\w+Keys\.\w+)\(/g,
    ))
      writers.add(m[1])
  }
  return { readers, writers }
}

/** Writers that no reader sits under: the key is the reader's, or a prefix of it. */
export function strayWriters(
  factories: Factory[],
  readers: Set<string>,
  writers: Set<string>,
): string[] {
  const tokens = new Map(factories.map((f) => [f.id, f.tokens]))
  const isPrefix = (a: (string | null)[], b: (string | null)[]) =>
    a.length <= b.length && a.every((t, i) => t === b[i])
  return [...writers].filter(
    (w) =>
      !tokens.has(w) || ![...readers].some((r) => isPrefix(tokens.get(w)!, tokens.get(r) ?? [])),
  )
}

/** Factories no source mentions outside the factory's own definition. */
export function deadFactories(factories: Factory[], sources: Record<string, string>): string[] {
  const stripped = Object.fromEntries(
    Object.entries(sources).map(([f, t]) => [f, stripComments(t)]),
  )
  return factories
    .filter((f) => {
      const used = Object.entries(stripped).some(([file, src]) =>
        [...src.matchAll(USES)].some(
          (m) =>
            m[1] === f.id && !(file === f.file && m.index! >= f.span[0] && m.index! < f.span[1]),
        ),
      )
      return !used
    })
    .map((f) => f.id)
}

const DIR = dirname(fileURLToPath(import.meta.url))
const SOURCES: Record<string, string> = Object.fromEntries(
  readdirSync(DIR)
    .filter((f) => f.endsWith(".ts") && !/\.test\.tsx?$/.test(f) && f !== "index.ts")
    .map((f) => [f, readFileSync(join(DIR, f), "utf8")]),
)

describe("key structure over lib/api/queries sources", () => {
  const factories = parseFactories(SOURCES)

  it("finds every domain's factories", () => {
    expect([...new Set(factories.map((f) => f.id.split(".")[0]))].sort()).toEqual([
      "adminKeys",
      "agentKeys",
      "authKeys",
      "boardKeys",
      "chartKeys",
      "feedbackKeys",
      "meKeys",
      "modelKeys",
      "networkKeys",
      "projectKeys",
      "reportKeys",
      "runKeys",
      "settingsKeys",
    ])
  })

  it("gives every root literal to exactly one file", () => {
    const shared = [...rootOwners(factories)].filter(([, files]) => files.size > 1)
    expect(shared).toEqual([])
  })

  it("stales only keys a read sits under", () => {
    const { readers, writers } = usesOf(SOURCES)
    expect(readers.size).toBeGreaterThan(10)
    expect(writers.size).toBeGreaterThan(10)
    expect(strayWriters(factories, readers, writers)).toEqual([])
  })

  it("leaves no factory unreferenced", () => {
    expect(deadFactories(factories, SOURCES)).toEqual([])
  })

  it("catches a root claimed by two files, a stray writer and a dead factory", () => {
    const fake = {
      "a.ts":
        'export const aKeys = {\n  all: () => ["x"] as const,\n  one: (id: string) => ["x", id] as const,\n  dead: () => ["dead"] as const,\n}\n',
      "b.ts":
        'export const bKeys = {\n  all: () => ["x"] as const,\n}\nuse(bKeys.all(), aKeys.one("1"), aKeys.all())\nqc.invalidateQueries({ queryKey: aKeys.all() })\nqc.invalidateQueries({ queryKey: bKeys.all() })\nuseQuery({ queryKey: aKeys.one("1") })\n',
      "c.ts":
        "qc.invalidateQueries({ queryKey: aKeys.dead() })\nqc.invalidateQueries({ queryKey: [...aKeys.one(1)] })\n",
    }
    const parsed = parseFactories(fake)
    expect([...rootOwners(parsed).get("x")!].sort()).toEqual(["a.ts", "b.ts"])
    const { readers, writers } = usesOf(fake)
    expect([...readers]).toEqual(["aKeys.one"])
    expect(
      strayWriters(parsed, readers, new Set([...writers, "aKeys.dead", "zKeys.missing"])),
    ).toEqual(["aKeys.dead", "zKeys.missing"])
    expect(deadFactories(parsed, { "a.ts": fake["a.ts"] })).toEqual([
      "aKeys.all",
      "aKeys.one",
      "aKeys.dead",
      "bKeys.all",
    ])
  })
})
