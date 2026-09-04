import { describe, expect, it } from "vitest"
import type { RunResponse } from "@/lib/api/client"
import { EMPTY_RUN_FORM, parseKeyValues, runToForm, toRunCreate, type RunForm } from "./run-form"

const PROJECT = "11111111-1111-1111-1111-111111111111"

const form = (patch: Partial<RunForm> = {}): RunForm => ({
  ...EMPTY_RUN_FORM,
  projectId: PROJECT,
  workflow: "https://github.com/org/wf.git",
  ...patch,
})

const body = (patch: Partial<RunForm> = {}, pinned?: string | null) => {
  const result = toRunCreate(form(patch), pinned)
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
  it("requires a project before anything else", () => {
    const result = toRunCreate(form({ projectId: "" }))
    expect(result).toEqual({
      ok: false,
      error: "Select a project for this run",
      field: "projectId",
    })
  })

  it("requires a workflow on an unpinned project, and names the field to blame", () => {
    const result = toRunCreate(form({ workflow: "   " }))
    expect(result).toEqual({
      ok: false,
      error: "Workflow repository URL is required",
      field: "workflow",
    })
  })

  it("reports unparseable environment variables", () => {
    const result = toRunCreate(form({ envVars: "NOT_A_PAIR" }))
    expect(result.ok).toBe(false)
  })

  it("emits project_id and sends null for every blank optional field", () => {
    expect(body()).toEqual({
      project_id: PROJECT,
      configfile: null,
      snakemake_args: null,
      env_vars: null,
      backend_id: null,
      visibility: "private",
    })
  })

  it("never emits a workflow or git ref field", () => {
    expect(body()).not.toHaveProperty("workflow")
    expect(body()).not.toHaveProperty("git_ref")
  })

  it("returns the trimmed workflow on an unpinned project", () => {
    const result = toRunCreate(form({ workflow: "  https://github.com/org/wf.git  " }))
    if (!result.ok) throw new Error(`expected ok, got: ${result.error}`)
    expect(result.workflow).toBe("https://github.com/org/wf.git")
    expect(result.body).not.toHaveProperty("workflow")
  })

  it("returns a null workflow once the project is pinned", () => {
    const result = toRunCreate(form({ workflow: "" }), "https://github.com/org/wf.git")
    if (!result.ok) throw new Error(`expected ok, got: ${result.error}`)
    expect(result.workflow).toBeNull()
    expect(result.body.project_id).toBe(PROJECT)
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

  it("maps the public switch onto visibility", () => {
    expect(body({ isPublic: true }).visibility).toBe("public")
  })
})

describe("runToForm", () => {
  it("carries the run's project and settings back into the form", () => {
    const run = {
      id: "r1",
      project_id: PROJECT,
      workflow: "https://github.com/org/wf.git",
      configfile: "config/test.yaml",
      backend: { id: "b1", name: "cluster" },
      snakemake_args: ["--until", "solve"],
      visibility: "public",
    } as unknown as RunResponse
    expect(runToForm(run)).toEqual({
      projectId: PROJECT,
      workflow: "https://github.com/org/wf.git",
      configfile: "config/test.yaml",
      backendId: "b1",
      snakemakeArgs: "--until solve",
      envVars: "",
      isPublic: true,
    })
  })
})
