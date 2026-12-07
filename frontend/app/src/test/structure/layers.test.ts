import { readdirSync, readFileSync } from "node:fs"
import { dirname, join, posix, relative, sep } from "node:path"
import { fileURLToPath } from "node:url"

import { describe, expect, it } from "vitest"

const SRC = join(dirname(fileURLToPath(import.meta.url)), "..", "..")

function under(path: string, prefix: string): boolean {
  return path === prefix || path.startsWith(`${prefix}/`)
}

/** Layer of a path under `src/` (no extension needed), or null if unclassified. */
export function layerOf(path: string): number | null {
  const p = path.replace(/\.(tsx?|css)$/, "")
  if (p === "App" || p === "main") return 7
  if (under(p, "shell")) return 6
  if (under(p, "features")) return 5
  if (under(p, "components/references")) return 4
  if (under(p, "workspace")) return 3
  if (under(p, "components/map") || under(p, "stores")) return 2
  if (under(p, "components/ui") || under(p, "components/chart") || /^components\/[^/]+$/.test(p))
    return 1
  if (under(p, "lib") || under(p, "hooks")) return 0
  return null
}

interface Edge {
  from: string
  to: string
  line: number
  typeOnly: boolean
}

function walk(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const full = join(dir, e.name)
    return e.isDirectory() ? walk(full) : [full]
  })
}

function isTypeOnly(clause: string): boolean {
  const c = clause.trim()
  if (c.startsWith("type ") || c.startsWith("type{")) return true
  const m = /^\{([^}]*)\}$/.exec(c)
  if (!m) return false
  const specs = m[1]
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean)
  return specs.length > 0 && specs.every((s) => s.startsWith("type "))
}

const STATIC =
  /\b(?:import|export)\b((?:(?!\b(?:import|export)\b)[^;'"])*?)\bfrom\s*["'](@\/[^"']+)["']/g
const BARE = /\bimport\s*["'](@\/[^"']+)["']/g
const DYNAMIC = /\bimport\(\s*["'](@\/[^"']+)["']\s*\)/g

function lineAt(text: string, index: number): number {
  return text.slice(0, index).split("\n").length
}

export function parseEdges(rel: string, text: string): Edge[] {
  const edges: Edge[] = []
  for (const m of text.matchAll(STATIC)) {
    edges.push({
      from: rel,
      to: m[2].slice(2),
      line: lineAt(text, m.index),
      typeOnly: isTypeOnly(m[1]),
    })
  }
  for (const re of [BARE, DYNAMIC]) {
    for (const m of text.matchAll(re)) {
      edges.push({
        from: rel,
        to: m[1].slice(2),
        line: lineAt(text, m.index),
        typeOnly: false,
      })
    }
  }
  return edges
}

const sources = walk(SRC)
  .map((file) => relative(SRC, file).split(sep).join("/"))
  .filter(
    (rel) =>
      /\.tsx?$/.test(rel) &&
      !/\.test\.[^/]+$/.test(rel) &&
      !rel.endsWith(".d.ts") &&
      !rel.startsWith("test/"),
  )

function collectEdges(): Edge[] {
  return sources.flatMap((rel) => parseEdges(rel, readFileSync(join(SRC, rel), "utf8")))
}

const noExt = (p: string) => p.replace(/\.(tsx?|css)$/, "")

interface DebtLine {
  from: string
  to: string
  unit: string
}

/** Lower-to-higher edges that stay, each with its unit. `from` and `to` are path prefixes. */
const DEBT: DebtLine[] = []

const STORES_ALLOWED = ["auth", "auth-provider", "dialogs"]
const STORES_DEBT: Record<string, string> = {}

function debtLine(e: Edge): DebtLine | undefined {
  const from = noExt(e.from)
  const to = noExt(e.to)
  return DEBT.find((d) => under(from, d.from) && under(to, d.to))
}

const isRegistryEdge = (e: Edge) =>
  e.from === "workspace/kinds.ts" && /^features\/[^/]+\/kind$/.test(noExt(e.to))

const testFiles = walk(SRC)
  .map((file) => relative(SRC, file).split(sep).join("/"))
  .filter((rel) => /\.test\.[^/]+$/.test(rel))

const underApi = (rel: string) => under(rel, "lib/api")

/** Files that opt a read out of the error boundary, each a decorative observer or a partial-failure surface. */
const ALLOWED_THROW_OPT_OUT = [
  // Name and status lookups for tabs, chips and glyphs: a failed lookup falls back to the path or id.
  "features/networks/kind.ts",
  "features/runs/kind.ts",
  "features/map/kind.ts",
  "features/map/MapWatch.tsx",
  "features/reports/kind.ts",
  "features/runs/RunStatusGlyph.tsx",
  "features/runs/RunChip.tsx",
  "components/references/kinds.tsx",
  // Overlays and partial-failure surfaces that render their own inline state beside the working part.
  "features/networks/map/MapView.tsx",
  "features/networks/map/data/use-data.ts",
  "features/networks/map/time/use-time.ts",
  "features/charts/ChartView.tsx",
  "features/map/MapStage.tsx",
  "features/boards/BoardView.tsx",
  "features/map/MapTab.tsx",
  "features/reports/at-items.ts",
  // The session bootstrap decides the app's mode, so it reads the error itself.
  "stores/auth-provider.tsx",
  // Decorative observers: a failed read there must not take the page down.
  "shell/AppShell.tsx", // breadcrumb name of the current project
  "features/assistant/MonitorCard.tsx", // run status on a monitor card
  "components/references/cards.tsx", // source-run and network cards inside a reference
  "features/networks/BoardWatch.tsx", // attention watcher, renders nothing
  "features/runs/BoardWatch.tsx", // attention watcher, renders nothing
  "features/map/layers/use-layer-states.ts", // a layer that fails to load shows its state, not a page error
]

const THROW_OPT_OUT = /\bthrowOnError:\s*false\b/

/** Sources outside lib/api/ that opt out of the boundary but are not listed. */
export function unlistedOptOuts(files: Record<string, string>, allowed: string[]): string[] {
  return Object.entries(files)
    .filter(([rel, text]) => !underApi(rel) && THROW_OPT_OUT.test(text) && !allowed.includes(rel))
    .map(([rel]) => rel)
}

/** Listed files that no longer contain the opt-out. */
export function staleOptOuts(files: Record<string, string>, allowed: string[]): string[] {
  return allowed.filter((rel) => !THROW_OPT_OUT.test(files[rel] ?? ""))
}

/** `fetch(`, `new EventSource(` and `useMutation(` outside lib/api/. */
export function shapeViolations(rel: string, text: string): string[] {
  if (underApi(rel)) return []
  return [/\bfetch\(/, /\bnew EventSource\(/, /\buseMutation\s*[<(]/]
    .filter((re) => re.test(text))
    .map((re) => `${rel}: ${re.source}`)
}

// useSubmit is exempt: its `error` is the form's mapped error line, not a query error.
const HOOK_ERROR_PATTERNS: [string, RegExp][] = [
  ["isError", /\bisError\b/],
  [
    "error destructured from a hook",
    /\{(?:[^{}]|\{[^{}]*\})*\berror\b(?:[^{}]|\{[^{}]*\})*\}\s*=\s*use(?!Submit\b)[A-Z]\w*\(/s,
  ],
  ["error read off a hook result", /\buse(?!Submit\b)[A-Z]\w*\((?:[^()]|\([^()]*\))*\)\.error\b/s],
]

/** Boundary-owned components never read a query's error themselves, unless listed. */
export function hookErrorReads(rel: string, text: string, allowed: string[]): string[] {
  if (!(under(rel, "features") || under(rel, "shell")) || allowed.includes(rel)) return []
  return HOOK_ERROR_PATTERNS.filter(([, re]) => re.test(text)).map(([name]) => `${rel}: ${name}`)
}

const TEST_MOCKS = [
  /vi\.mock\(\s*["']@\/lib\/api/,
  /vi\.mock\(\s*["']@\/stores\/auth/,
  /vi\.mock\(\s*["']sonner["']/,
]

/** Tests mount through renderApp and route fetch; they never mock the data layer, the session or sonner. */
export function forbiddenMocks(rel: string, text: string): string[] {
  if (rel === "test/setup.ts") return []
  return TEST_MOCKS.filter((re) => re.test(text)).map((re) => `${rel}: ${re.source}`)
}

const sourceTexts = Object.fromEntries(
  sources.map((rel) => [rel, readFileSync(join(SRC, rel), "utf8")]),
)

const edges = collectEdges()
const valueEdges = edges.filter((e) => !e.typeOnly)

describe("layerOf", () => {
  it.each([
    ["lib/api/client.ts", 0],
    ["hooks/use-x.ts", 0],
    ["components/ui/button.tsx", 1],
    ["components/NotFound", 1],
    ["components/use-list-state.ts", 1],
    ["components/chart/x.tsx", 1],
    ["lib/theme", 0],
    ["components/map/scene.ts", 2],
    ["components/map/MapCanvas.tsx", 2],
    ["workspace", 3],
    ["components/references/X.tsx", 4],
    ["components/palette-swatch.tsx", 1],
    ["features/networks", 5],
    ["shell/Sidebar.tsx", 6],
    ["App.tsx", 7],
    ["main.tsx", 7],
    ["test/setup.ts", null],
    ["index.css", null],
  ])("%s -> %s", (path, layer) => {
    expect(layerOf(path)).toBe(layer)
  })
})

describe("parseEdges", () => {
  it("keeps a value re-export after an export type line", () => {
    const e = parseEdges("lib/a.ts", 'export type Id = number\nexport { b } from "@/stores/x"\n')
    expect(e.map((x) => x.typeOnly)).toEqual([false])
  })

  it("keeps a value import after a comment mentioning import type", () => {
    const e = parseEdges("lib/a.ts", '// import type helpers\nimport { b } from "@/stores/x"\n')
    expect(e.map((x) => x.typeOnly)).toEqual([false])
  })

  it("marks import type as type-only", () => {
    const e = parseEdges("lib/a.ts", 'import type { B } from "@/stores/x"\n')
    expect(e.map((x) => x.typeOnly)).toEqual([true])
  })
})

const ANY_SPECIFIER = /\b(?:from|import)\s*\(?\s*["']([^"']+)["']/g

/** Specifiers in `text` that resolve into `features/charts/compilers` or to the `features/charts` barrel, from `@/` or relative paths. */
export function compilerReaches(rel: string, text: string): string[] {
  const hits: string[] = []
  for (const m of text.matchAll(ANY_SPECIFIER)) {
    const spec = m[1]
    const target = spec.startsWith("@/")
      ? spec.slice(2)
      : spec.startsWith(".")
        ? posix.join(posix.dirname(rel), spec)
        : null
    if (target === null) continue
    const path = noExt(target)
    if (
      under(path, "features/charts/compilers") ||
      path === "features/charts" ||
      path === "features/charts/index"
    ) {
      hits.push(`${rel}:${lineAt(text, m.index)} -> ${spec}`)
    }
  }
  return hits
}

describe("compilerReaches", () => {
  const reach = (text: string) => compilerReaches("features/map/model.ts", text)

  it("catches static, type-only and dynamic imports of the compilers", () => {
    expect(reach('import { a } from "@/features/charts/compilers/maps"\n')).toHaveLength(1)
    expect(reach('import type { A } from "@/features/charts/compilers/types"\n')).toHaveLength(1)
    expect(reach('const m = await import("@/features/charts/compilers/maps")\n')).toHaveLength(1)
  })

  it("catches relative paths that resolve into the compilers", () => {
    expect(reach('import { a } from "../charts/compilers/maps"\n')).toHaveLength(1)
    expect(reach('import type { A } from "../charts/compilers"\n')).toHaveLength(1)
    expect(reach('import("../charts/compilers/maps")\n')).toHaveLength(1)
  })

  it("catches the barrel, exact or via index, and re-exports", () => {
    expect(reach('import { a } from "@/features/charts"\n')).toHaveLength(1)
    expect(reach('import { a } from "@/features/charts/index"\n')).toHaveLength(1)
    expect(reach('export { a } from "../charts"\n')).toHaveLength(1)
  })

  it("allows the style, geo-style and format modules", () => {
    expect(reach('import { a } from "@/features/charts/geo-style"\n')).toEqual([])
    expect(reach('import { a } from "@/features/charts/format"\n')).toEqual([])
    expect(reach('import { a } from "../charts/palette"\n')).toEqual([])
  })
})

describe("frontend layers", () => {
  it("classifies every source file", () => {
    expect(sources.filter((f) => layerOf(f) === null)).toEqual([])
  })

  it("classifies every @/ specifier", () => {
    const unknown = edges
      .filter((e) => layerOf(e.to) === null && !e.to.startsWith("assets/"))
      .map((e) => `${e.from}:${e.line} -> @/${e.to}`)
    expect(unknown).toEqual([])
  })

  it("imports only downward, except the registry edge and listed debt", () => {
    const bad: string[] = []
    const used = new Set<DebtLine>()
    for (const e of valueEdges) {
      const from = layerOf(e.from)
      const to = layerOf(e.to)
      if (from === null || to === null || from >= to) continue
      if (isRegistryEdge(e)) continue
      const line = debtLine(e)
      if (line) {
        used.add(line)
        continue
      }
      bad.push(`${e.from}:${e.line} (layer ${from}) -> @/${e.to} (layer ${to})`)
    }
    expect(bad).toEqual([])
    const stale = DEBT.filter((d) => !used.has(d))
    expect(stale, "debt lines matching no edge").toEqual([])
  })

  it("keeps stores/ to the allowlist plus listed debt", () => {
    const files = readdirSync(join(SRC, "stores"))
      .filter((f) => /\.tsx?$/.test(f) && !/\.test\./.test(f))
      .map((f) => f.replace(/\.tsx?$/, ""))
    const allowed = new Set([...STORES_ALLOWED, ...Object.keys(STORES_DEBT)])
    expect(files.filter((f) => !allowed.has(f))).toEqual([])
    const stale = Object.keys(STORES_DEBT).filter((f) => !files.includes(f))
    expect(stale, "stores debt entries with no file").toEqual([])
  })

  it("keeps components/map free of features/ and workspace/, even as types", () => {
    const bad = edges
      .filter(
        (e) =>
          under(e.from, "components/map") && (under(e.to, "features") || under(e.to, "workspace")),
      )
      .map((e) => `${e.from}:${e.line} -> @/${e.to}`)
    expect(bad).toEqual([])
  })

  it("keeps features/charts free of features/map, even as types and dynamic imports", () => {
    const bad = edges
      .filter((e) => under(e.from, "features/charts") && under(e.to, "features/map"))
      .map((e) => `${e.from}:${e.line} -> @/${e.to}`)
    expect(bad).toEqual([])
  })

  it("keeps features/map/layers free of the compilers and the charts barrel, even as types and dynamic imports", () => {
    const dir = join(SRC, "features/map/layers")
    const files = readdirSync(dir).filter((f) => /\.tsx?$/.test(f) && !/\.test\.tsx?$/.test(f))
    expect(files.length).toBeGreaterThan(0)
    for (const f of files) {
      const rel = `features/map/layers/${f}`
      expect(compilerReaches(rel, readFileSync(join(SRC, rel), "utf8"))).toEqual([])
    }
  })

  it("imports kind.ts only from workspace/kinds.ts, and @/workspace as a type from kind.ts", () => {
    const bad: string[] = []
    for (const e of valueEdges) {
      if (/(^|\/)kind$/.test(noExt(e.to)) && e.from !== "workspace/kinds.ts") {
        bad.push(`${e.from}:${e.line} imports @/${e.to} at runtime`)
      }
    }
    for (const e of valueEdges) {
      if (/^features\/[^/]+\/kind\.tsx?$/.test(e.from) && under(e.to, "workspace")) {
        bad.push(`${e.from}:${e.line} imports @/${e.to} as a value`)
      }
    }
    expect(bad).toEqual([])
  })
})

describe("data-layer rules", () => {
  it("keeps fetch, EventSource and useMutation under lib/api/", () => {
    expect(
      Object.entries(sourceTexts).flatMap(([rel, text]) => shapeViolations(rel, text)),
    ).toEqual([])
  })

  it("opts out of the error boundary only in the listed files, and every listed file does", () => {
    expect(unlistedOptOuts(sourceTexts, ALLOWED_THROW_OPT_OUT)).toEqual([])
    expect(staleOptOuts(sourceTexts, ALLOWED_THROW_OPT_OUT)).toEqual([])
  })

  it("reads no query error in features/ and shell/ outside the opt-out list", () => {
    const bad = Object.entries(sourceTexts).flatMap(([rel, text]) =>
      hookErrorReads(rel, text, ALLOWED_THROW_OPT_OUT),
    )
    expect(bad).toEqual([])
  })

  it("mocks neither the data layer, the session nor sonner in tests", () => {
    const bad = testFiles.flatMap((rel) =>
      forbiddenMocks(rel, readFileSync(join(SRC, rel), "utf8")),
    )
    expect(bad).toEqual([])
  })

  describe("helpers", () => {
    it("flags a fetch call outside lib/api and not inside it", () => {
      expect(shapeViolations("features/x/A.tsx", "await fetch('/a')")).toHaveLength(1)
      expect(
        shapeViolations("features/x/A.tsx", "new EventSource(u); useMutation({})"),
      ).toHaveLength(2)
      expect(shapeViolations("features/x/A.tsx", "useMutation<A, B>({})")).toHaveLength(1)
      expect(shapeViolations("features/x/A.tsx", "qc.refetch(); fetchQuery()")).toEqual([])
      expect(shapeViolations("lib/api/stream.ts", "new EventSource(u)")).toEqual([])
    })

    it("flags an unlisted opt-out and a listed file without one", () => {
      const files = {
        "features/x/A.tsx": "useRun(id, { throwOnError: false })",
        "features/x/B.tsx": "useRun(id)",
      }
      expect(unlistedOptOuts(files, [])).toEqual(["features/x/A.tsx"])
      expect(unlistedOptOuts(files, ["features/x/A.tsx"])).toEqual([])
      expect(staleOptOuts(files, ["features/x/B.tsx"])).toEqual(["features/x/B.tsx"])
      expect(unlistedOptOuts({ "lib/api/queries/x.ts": "throwOnError: false" }, [])).toEqual([])
    })

    it("flags isError and an error read off a hook result", () => {
      const list: string[] = []
      expect(hookErrorReads("features/x/A.tsx", "const { isError } = x", list)).toHaveLength(1)
      expect(
        hookErrorReads("shell/A.tsx", "const { data,\n  error: e } = useRun(id)", list),
      ).toHaveLength(1)
      expect(
        hookErrorReads("shell/A.tsx", "const e = useRun(id, { a: 1 }).error", list),
      ).toHaveLength(1)
      expect(hookErrorReads("features/x/A.tsx", "const { data } = useRun(id)", list)).toEqual([])
      expect(
        hookErrorReads("features/x/A.tsx", "const { error } = useRun(id)", ["features/x/A.tsx"]),
      ).toEqual([])
      expect(hookErrorReads("features/x/A.tsx", "const { error } = useSubmit(fn)", list)).toEqual(
        [],
      )
      expect(
        hookErrorReads("features/x/A.tsx", "const { error } = useQuery(fn)", list),
      ).toHaveLength(1)
      expect(hookErrorReads("stores/a.tsx", "const { error } = useRun(id)", list)).toEqual([])
    })

    it("flags a mock of the data layer, the session or sonner, except in setup", () => {
      // Built from parts so this file does not trip the rule it tests.
      const mock = (mod: string) => `vi.${"mock"}("${mod}", () => ({}))`
      expect(forbiddenMocks("a.test.tsx", mock("@/lib/api/client"))).toHaveLength(1)
      expect(forbiddenMocks("a.test.tsx", mock("@/stores/auth"))).toHaveLength(1)
      expect(forbiddenMocks("a.test.fixtures.ts", mock("sonner"))).toHaveLength(1)
      expect(forbiddenMocks("test/setup.ts", mock("sonner"))).toEqual([])
    })
  })
})
