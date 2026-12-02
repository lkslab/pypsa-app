import { readdirSync, readFileSync } from "node:fs"
import { dirname, join, relative, sep } from "node:path"
import { fileURLToPath } from "node:url"

import { describe, expect, it } from "vitest"

const SRC = join(dirname(fileURLToPath(import.meta.url)), "..", "..")

/** The only file that may read the deployment mode: it turns the mode into capabilities. */
const EXEMPT = "stores/auth-provider.tsx"

const MODE = String.raw`["'](?:local|server)["']`
const RULES: [string, RegExp][] = [
  ["deployment-mode", /\b(?:deploymentMode|DeploymentMode)\b/],
  ["mode-compare", new RegExp(String.raw`(?:[!=]==?\s*${MODE}|${MODE}\s*[!=]==?)`)],
]

/** `path:line: rule` for every mode read outside the auth provider. */
export function modeReads(rel: string, text: string): string[] {
  if (rel === EXEMPT) return []
  return text
    .split("\n")
    .flatMap((line, i) =>
      RULES.filter(([, re]) => re.test(line)).map(([rule]) => `${rel}:${i + 1}: ${rule}`),
    )
}

function walk(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const full = join(dir, e.name)
    return e.isDirectory() ? walk(full) : [full]
  })
}

const sources = walk(SRC)
  .map((file) => relative(SRC, file).split(sep).join("/"))
  .filter(
    (rel) => /\.tsx?$/.test(rel) && !/\.test\.[^/]+$/.test(rel) && rel !== "lib/api/schema.d.ts",
  )

describe("deployment mode reads", () => {
  it("keeps the mode inside the auth provider", () => {
    const bad = sources.flatMap((rel) => modeReads(rel, readFileSync(join(SRC, rel), "utf8")))
    expect(bad).toEqual([])
  })

  describe("helpers", () => {
    it("flags the deployment mode identifiers", () => {
      expect(modeReads("a.tsx", "const { deploymentMode } = useAuth()")).toEqual([
        "a.tsx:1: deployment-mode",
      ])
      expect(modeReads("a.ts", "type X = DeploymentMode")).toEqual(["a.ts:1: deployment-mode"])
    })

    it("flags a comparison against a mode literal on either side", () => {
      for (const src of [
        'if (version.mode === "local") {}',
        "if (m !== 'server') {}",
        'x == "local"',
        'x != "server"',
        'if ("local" === version.mode) {}',
        "if ('server' != m) {}",
      ]) {
        expect(modeReads("a.tsx", src), src).toEqual(["a.tsx:1: mode-compare"])
      }
    })

    it("reports the line of each hit", () => {
      expect(modeReads("a.tsx", 'ok\nok\nm === "local"')).toEqual(["a.tsx:3: mode-compare"])
    })

    it("allows a bare version.mode text read and other literals", () => {
      expect(modeReads("a.tsx", "<span>{version?.mode ?? 'unknown'}</span>")).toEqual([])
      expect(modeReads("a.tsx", 'if (kind === "local-file") {}')).toEqual([])
    })

    it("skips the auth provider", () => {
      expect(modeReads(EXEMPT, 'deploymentMode; m === "local"')).toEqual([])
    })
  })
})
