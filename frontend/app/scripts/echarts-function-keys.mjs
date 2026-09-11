#!/usr/bin/env node
// Generates the ECharts function-only key list the figure validator (a later
// backend task) uses as a blocklist: every `EChartsOption` path whose value
// type is a function (or a method signature) on every non-undefined
// constituent, across the union of all series kinds. A JSON string sitting at
// one of these paths is never valid ECharts option data (e.g. a template
// string written where `tooltip.valueFormatter` wants a callback), so the
// validator rejects it with a named fix instead of forwarding it to ECharts.
//
// Walks the `echarts` package's own bundled `.d.ts` via the TypeScript
// compiler API (`typescript/unstable/sync`, the native "tsgo" port shipped by
// the `typescript` devDependency), rather than hand-maintaining the list:
// re-running this script after an `echarts` bump picks up new/renamed
// function-only keys for free. `--check` (used by `make check`) fails instead
// of overwriting when the committed JSON has drifted from the types.

import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs"
import { createRequire } from "node:module"
import { tmpdir } from "node:os"
import path from "node:path"
import { fileURLToPath, pathToFileURL } from "node:url"

import { API, SignatureKind, TypeFlags } from "typescript/unstable/sync"

const require = createRequire(import.meta.url)

const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url))
const APP_DIR = path.resolve(SCRIPT_DIR, "..")
const ECHARTS_DTS = path.resolve(APP_DIR, "node_modules/echarts/types/dist/echarts.d.ts")
const OUTPUT_PATH = path.resolve(
  APP_DIR,
  "../../src/pypsa_app/backend/services/agent/echarts_function_keys.json",
)

// How many `.prop` / `[]` steps to follow from `EChartsOption` itself. Bounds
// the walk against the option graph's self-references (e.g. `baseOption?:
// EChartsOption`, `options?: EChartsOption[]`) — depth strictly decreases on
// every recursive step, so this alone guarantees termination.
const DEPTH_CAP = 8

// Flags that mark a type as never carrying properties worth walking into
// (primitives, type-system machinery) — as opposed to TypeFlags.Object /
// Intersection, which cover interfaces, object literals and arrays.
const NON_STRUCTURAL_FLAGS =
  TypeFlags.StringLike |
  TypeFlags.NumberLike |
  TypeFlags.BooleanLike |
  TypeFlags.BigIntLike |
  TypeFlags.ESSymbolLike |
  TypeFlags.Void |
  TypeFlags.Undefined |
  TypeFlags.Null |
  TypeFlags.Never |
  TypeFlags.Any |
  TypeFlags.Unknown |
  TypeFlags.TypeParameter |
  TypeFlags.Index |
  TypeFlags.IndexedAccess |
  TypeFlags.Conditional |
  TypeFlags.Substitution |
  TypeFlags.TemplateLiteral |
  TypeFlags.StringMapping

function isFunctionLike(checker, type) {
  return checker.getSignaturesOfType(type, SignatureKind.Call).length > 0
}

/** A type's non-`undefined` union constituents (or the type itself, singleton, if it is not a union). */
function definedConstituents(type) {
  const parts = type.isUnionType() ? type.getTypes() : [type]
  return parts.filter((part) => (part.flags & TypeFlags.Undefined) === 0)
}

// Only recurse into types `echarts.d.ts` itself declares. Chart option
// properties reach out to ambient lib types too (`ImageLike` resolves to
// `HTMLImageElement | HTMLCanvasElement | HTMLVideoElement`, style tuples are
// plain arrays), and those bring their own huge, unrelated method surfaces
// (`HTMLImageElement.addEventListener`, `Array.prototype.forEach`, ...) that
// are never reachable through an authored chart option and would otherwise
// dominate the output. Series option types (e.g. `BarSeriesOption`) are
// intersections of several mixins and so carry no `.getSymbol()` of their
// own — only an alias symbol for the `type X = A & B` declaration — so both
// are checked. A type with neither counts as non-local too.
function isLocalToEcharts(type, echartsPath) {
  const symbol = type.getSymbol() ?? type.getAliasSymbol()
  if (!symbol) return false
  return symbol.declarations.some((declaration) => declaration.path === echartsPath)
}

function typeOfProperty(checker, propertySymbol) {
  const declaration = propertySymbol.valueDeclaration?.resolve()
  return declaration
    ? checker.getTypeOfSymbolAtLocation(propertySymbol, declaration)
    : checker.getTypeOfSymbol(propertySymbol)
}

const EMPTY_SUFFIXES = new Set()

// The option graph reuses the same handful of interfaces enormously (style,
// label, emphasis/blur/select states, ...) across dozens of series and
// component kinds, so walking it naively — re-deriving each shared type's
// contribution to the key list separately under every path that reaches it —
// blows up combinatorially well before the depth cap stops it. `suffixesFor`
// instead computes, once per (type-shape, remaining-depth) pair, the set of
// *relative* path suffixes rooted at that type that are function-only; a
// result of `""` means the type itself is function-only at this depth.
// Callers prepend their own path prefix, so the same cached computation
// serves every place the type is reachable from. `memo` is created fresh per
// `generateKeys()` call (type ids are only stable within one checker
// session), keyed on the constituent type ids rather than the type object
// itself so that a union's constituents can be recombined into one key.
function memoKey(constituents, depth) {
  const ids = constituents.map((constituent) => constituent.id)
  ids.sort((a, b) => a - b)
  return `${depth}:${ids.join(",")}`
}

// Relative path suffixes (see above) reachable from `type`, found at `depth`
// steps from the root (the root's own top-level properties are depth 1).
// Each union constituent is walked separately rather than through the
// union's own (intersection-only) property list, which is what lets a
// property present on only one series kind — e.g. `renderItem`, only on the
// custom series — still surface as `series[].renderItem`.
function suffixesFor(ctx, type, depth) {
  const { checker, memo, echartsPath } = ctx
  if (depth > DEPTH_CAP) return EMPTY_SUFFIXES
  const constituents = definedConstituents(type)
  if (constituents.length === 0) return EMPTY_SUFFIXES

  const key = memoKey(constituents, depth)
  const cached = memo.get(key)
  if (cached) return cached

  const result = new Set()
  memo.set(key, result)

  if (constituents.every((constituent) => isFunctionLike(checker, constituent))) {
    result.add("")
    return result
  }

  for (const constituent of constituents) {
    if (checker.isArrayType(constituent) || checker.isTupleType(constituent)) {
      for (const elementType of checker.getTypeArguments(constituent)) {
        for (const suffix of suffixesFor(ctx, elementType, depth + 1)) result.add(`[]${suffix}`)
      }
      continue
    }
    if (isFunctionLike(checker, constituent)) continue
    if ((constituent.flags & NON_STRUCTURAL_FLAGS) !== 0) continue
    if ((constituent.flags & (TypeFlags.Object | TypeFlags.Intersection)) === 0) continue
    if (!isLocalToEcharts(constituent, echartsPath)) continue

    for (const propertySymbol of checker.getPropertiesOfType(constituent)) {
      const propertyType = typeOfProperty(checker, propertySymbol)
      for (const suffix of suffixesFor(ctx, propertyType, depth + 1)) {
        result.add(`.${propertySymbol.name}${suffix}`)
      }
    }
  }

  return result
}

/**
 * Generates the function-only key list. Synchronous: the compiler API spawns
 * and blocks on a native `tsgo` subprocess per call, so callers that need the
 * result more than once (e.g. the byte-stability check) should call this
 * again rather than trying to reuse a checker across calls.
 *
 * @returns {{ echarts: string, keys: string[] }}
 */
export function generateKeys() {
  const echartsVersion = require("echarts/package.json").version
  const tmpDir = mkdtempSync(path.join(tmpdir(), "echarts-function-keys-"))
  const tsconfigPath = path.join(tmpDir, "tsconfig.json")
  writeFileSync(
    tsconfigPath,
    JSON.stringify({
      compilerOptions: {
        target: "es2023",
        module: "esnext",
        skipLibCheck: true,
        strict: true,
        noEmit: true,
      },
      files: [ECHARTS_DTS],
    }),
  )

  const api = new API()
  try {
    const snapshot = api.updateSnapshot({ openProjects: [tsconfigPath] })
    const project = snapshot.getProject(tsconfigPath)
    if (!project) throw new Error(`could not open a TypeScript project for ${ECHARTS_DTS}`)

    const { checker, program } = project
    const sourceFile = program.getSourceFile(ECHARTS_DTS)
    if (!sourceFile) throw new Error(`${ECHARTS_DTS} did not load as a program source file`)

    const moduleSymbol = checker.getSymbolAtLocation(sourceFile)
    if (!moduleSymbol) throw new Error(`${ECHARTS_DTS} has no module symbol`)

    const optionSymbol = checker
      .getExportsOfModule(moduleSymbol)
      .find((exported) => exported.name === "EChartsOption")
    if (!optionSymbol) throw new Error("EChartsOption is not exported by echarts.d.ts")

    const optionType = checker.getDeclaredTypeOfSymbol(optionSymbol)
    const ctx = { checker, memo: new Map(), echartsPath: sourceFile.path }
    const keys = new Set()
    for (const propertySymbol of checker.getPropertiesOfType(optionType)) {
      const propertyType = typeOfProperty(checker, propertySymbol)
      for (const suffix of suffixesFor(ctx, propertyType, 1)) {
        keys.add(`${propertySymbol.name}${suffix}`)
      }
    }

    return { echarts: echartsVersion, keys: [...keys].sort() }
  } finally {
    api.close()
    rmSync(tmpDir, { recursive: true, force: true })
  }
}

/** Stable JSON rendering shared by the write and `--check` paths: 2-space indent, one trailing newline. */
export function formatOutput(data) {
  return `${JSON.stringify(data, null, 2)}\n`
}

function main() {
  const check = process.argv.includes("--check")
  const output = formatOutput(generateKeys())

  if (check) {
    let committed
    try {
      committed = readFileSync(OUTPUT_PATH, "utf8")
    } catch {
      committed = null
    }
    if (committed !== output) {
      console.error(
        `${path.relative(APP_DIR, OUTPUT_PATH)} is out of date with the echarts types.\n` +
          "Run `npm run gen:echarts-keys` and commit the result.",
      )
      process.exitCode = 1
      return
    }
    console.error(`${path.relative(APP_DIR, OUTPUT_PATH)} is up to date.`)
    return
  }

  writeFileSync(OUTPUT_PATH, output)
  console.error(`Wrote ${JSON.parse(output).keys.length} keys to ${path.relative(APP_DIR, OUTPUT_PATH)}.`)
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) {
  main()
}
