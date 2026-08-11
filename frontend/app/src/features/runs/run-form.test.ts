import { describe, expect, it } from "vitest"
import { EMPTY_RUN_FORM, parseKeyValues, toRunCreate, type RunForm } from "./run-form"

const form = (patch: Partial<RunForm> = {}): RunForm => ({
  ...EMPTY_RUN_FORM,
  workflow: "https://github.com/org/wf.git",
  ...patch,
})

const body = (patch: Partial<RunForm> = {}) => {
  const result = toRunCreate(form(patch))
  if (!result.ok) throw new Error(`expected ok, got: ${result.error}`)
  return result.body
}

describe("parseKeyValues", () => {
  it("skips blanks and comments", () => {
    expect(parseKeyValues("A=1\n\n# note\nB=2")).toEqual({ A: "1", B: "2" })
  })

  it("keeps '=' inside the value", () => {
    expect(parseKeyValues("URL=https://x/?a=b")).toEqual({ URL: "https://x/?a=b" })
  })

  it("rejects a line with no '='", () => {
    expect(parseKeyValues("A=1\noops")).toBeNull()
  })
})

describe("toRunCreate", () => {
  it("requires a workflow", () => {
    const result = toRunCreate(form({ workflow: "   " }))
    expect(result).toEqual({ ok: false, error: "Workflow repository URL is required" })
  })

  it("reports unparseable environment variables", () => {
    const result = toRunCreate(form({ envVars: "NOT_A_PAIR" }))
    expect(result.ok).toBe(false)
  })

  it("sends null for every blank optional field", () => {
    expect(body()).toEqual({
      workflow: "https://github.com/org/wf.git",
      git_ref: null,
      configfile: null,
      snakemake_args: null,
      env_vars: null,
      import_networks: null,
      cache: null,
      backend_id: null,
      visibility: "private",
    })
  })

  it("splits snakemake arguments on whitespace", () => {
    expect(body({ snakemakeArgs: "  --until  solve all " }).snakemake_args).toEqual([
      "--until",
      "solve",
      "all",
    ])
  })

  it("keeps a quoted value with a space in it as one argument", () => {
    expect(body({ snakemakeArgs: '--config name="my scenario" --cores 4' }).snakemake_args).toEqual([
      "--config",
      "name=my scenario",
      "--cores",
      "4",
    ])
    expect(body({ snakemakeArgs: "--config name='my scenario'" }).snakemake_args).toEqual([
      "--config",
      "name=my scenario",
    ])
  })

  it("treats whitespace-only arguments as unset", () => {
    expect(body({ snakemakeArgs: "   " }).snakemake_args).toBeNull()
  })

  it("trims and drops blank lines in the list fields", () => {
    expect(body({ importNetworks: " a.nc \n\n b.nc \n" }).import_networks).toEqual(["a.nc", "b.nc"])
  })

  it("omits the cache unless both a key and at least one directory are given", () => {
    expect(body({ cacheKey: "k" }).cache).toBeNull()
    expect(body({ cacheDirs: "./data" }).cache).toBeNull()
    expect(body({ cacheKey: " k ", cacheDirs: " ./data \n" }).cache).toEqual({
      key: "k",
      dirs: ["./data"],
    })
  })

  it("maps the public switch onto visibility", () => {
    expect(body({ isPublic: true }).visibility).toBe("public")
  })
})
