import { spawnSync } from "node:child_process"
import { readdirSync, readFileSync } from "node:fs"
import { dirname, join, relative, sep } from "node:path"
import { fileURLToPath } from "node:url"

import { describe, expect, it } from "vitest"

const SRC = join(dirname(fileURLToPath(import.meta.url)), "..", "..")
const APP_DIR = join(SRC, "..")
const FIXTURES = "design-lint-fixtures"

function walk(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const full = join(dir, e.name)
    return e.isDirectory() ? walk(full) : [full]
  })
}

/** `eslint-disable` lines per file, omitting files without one; the caller chooses the files. */
export function pragmaCounts(files: Record<string, string>): Record<string, number> {
  const counts: Record<string, number> = {}
  for (const [rel, text] of Object.entries(files)) {
    const n = text.split("\n").filter((l) => /\beslint-disable\b/.test(l)).length
    if (n > 0) counts[rel] = n
  }
  return counts
}

interface Diagnostic {
  filename: string
  code: string
}

/** Null when the fixture meets its `Expect:` line, else a description of the miss. */
export function fixtureVerdict(
  rel: string,
  expect: string | null,
  diagnostics: Diagnostic[],
): string | null {
  const seen = diagnostics.map((d) => d.code).join(", ") || "none"
  if (expect === null) return `${rel}: missing Expect: line (seen: ${seen})`
  if (expect === "clean") {
    if (!rel.endsWith(".pass.tsx")) return `${rel}: Expect: clean needs a .pass.tsx name`
    return diagnostics.length === 0 ? null : `${rel}: expected clean, seen: ${seen}`
  }
  const m = /^([^/\s]+)\/(\S+)$/.exec(expect)
  if (!m || !rel.endsWith(".fail.tsx")) {
    return `${rel}: Expect: ${expect} needs <plugin>/<rule> and a .fail.tsx name`
  }
  const code = `${m[1]}(${m[2]})`
  return diagnostics.some((d) => d.code === code) ? null : `${rel}: expected ${code}, seen: ${seen}`
}

describe("eslint-disable pragmas", () => {
  it("stay on the pinned files with the pinned counts", () => {
    const files: Record<string, string> = {}
    for (const path of walk(SRC)) {
      const rel = relative(SRC, path).split(sep).join("/")
      if (!/\.tsx?$/.test(rel) || /\.test\./.test(rel) || rel.startsWith("components/ui/")) continue
      files[rel] = readFileSync(path, "utf8")
    }
    expect(pragmaCounts(files)).toEqual({
      "workspace/UrlSync.tsx": 2,
      "features/reports/use-report-doc.ts": 1,
      "lib/api/queries/runs.ts": 1,
      "components/use-list-state.ts": 1,
      "shell/SidebarExplorer.tsx": 1,
      "shell/CommandPalette.tsx": 1,
      "features/reports/SlashMenu.tsx": 1,
      "features/reports/AtMenu.tsx": 1,
    })
  })

  it("counts pragma lines per file and skips clean files", () => {
    expect(
      pragmaCounts({
        "a.ts": "// eslint-disable-next-line x\nfoo()\n/* eslint-disable y */",
        "b.ts": "const eslintDisabled = 1",
      }),
    ).toEqual({ "a.ts": 2 })
  })
})

describe("shadcn and design config fixtures", () => {
  it("every fixture meets its Expect: line", () => {
    const run = spawnSync(
      join(APP_DIR, "node_modules/.bin/oxlint"),
      ["-c", ".oxlintrc.fixtures.json", "-f", "json", FIXTURES],
      { cwd: APP_DIR, encoding: "utf8" },
    )
    if (run.error) throw run.error
    if (!run.stdout) throw new Error(`oxlint wrote nothing (status ${run.status}): ${run.stderr}`)
    const diagnostics: Diagnostic[] = JSON.parse(run.stdout).diagnostics
    const failures: string[] = []
    const fixtures = walk(join(APP_DIR, FIXTURES)).filter((p) => p.endsWith(".tsx"))
    expect(fixtures.length).toBeGreaterThan(0)
    for (const path of fixtures) {
      const rel = relative(APP_DIR, path).split(sep).join("/")
      const first = readFileSync(path, "utf8").split("\n")[0] ?? ""
      const expected = /Expect: *(\S+)/.exec(first)?.[1] ?? null
      const own = diagnostics.filter((d) => join(APP_DIR, d.filename) === path)
      const miss = fixtureVerdict(rel, expected, own)
      if (miss) failures.push(miss)
    }
    expect(failures).toEqual([])
  }, 60_000)

  it("judges clean, matching and mismatching diagnostics", () => {
    const d = [{ filename: "x", code: "shadcn(no-raw-color)" }]
    expect(fixtureVerdict("a.pass.tsx", "clean", [])).toBeNull()
    expect(fixtureVerdict("a.pass.tsx", "clean", d)).toContain("expected clean")
    expect(fixtureVerdict("a.fail.tsx", "shadcn/no-raw-color", d)).toBeNull()
    expect(fixtureVerdict("a.fail.tsx", "shadcn/other", d)).toContain("expected shadcn(other)")
    expect(fixtureVerdict("a.fail.tsx", "shadcn/no-raw-color", [])).toContain("seen: none")
    expect(fixtureVerdict("a.tsx", "clean", [])).toContain(".pass.tsx")
    expect(fixtureVerdict("a.fail.tsx", null, [])).toContain("missing Expect")
  })
})
