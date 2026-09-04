/**
 * The new-run form's fields and the translation into a RunCreate body. Kept out
 * of the dialog because the interesting part is the parsing — blank means "not
 * set", one textarea is KEY=value lines, another is shell-quoted args — and none
 * of it needs a rendered component to be checked.
 */
import type { RunCreate, RunResponse } from "@/lib/api/client"

export interface RunForm {
  projectId: string
  workflow: string
  configfile: string
  backendId: string
  snakemakeArgs: string
  envVars: string
  isPublic: boolean
}

export const EMPTY_RUN_FORM: RunForm = {
  projectId: "",
  workflow: "",
  configfile: "",
  backendId: "",
  snakemakeArgs: "",
  envVars: "",
  isPublic: false,
}

/**
 * Parse "KEY=value" lines into a record; ignores blanks and comments.
 * Returns null when a line has no `=`, which the caller reports as invalid input.
 */
export function parseKeyValues(text: string): Record<string, string> | null {
  const out: Record<string, string> = {}
  for (const line of text.split("\n")) {
    const t = line.trim()
    if (!t || t.startsWith("#")) continue
    const eq = t.indexOf("=")
    if (eq === -1) return null
    out[t.slice(0, eq).trim()] = t.slice(eq + 1)
  }
  return out
}

/**
 * Split a command line into arguments the way a shell would, so a quoted value
 * with a space in it stays one argument. Each argument goes to the backend as a
 * list item and is never re-parsed, so the quotes themselves come off here.
 */
export function splitArgs(text: string): string[] {
  return (text.match(/(?:[^\s"']+|"[^"]*"|'[^']*')+/g) ?? []).map((token) =>
    token.replace(/"([^"]*)"|'([^']*)'/g, (_, dq, sq) => dq ?? sq),
  )
}

/**
 * Refill the form from a run that already happened, for "run it again". The
 * inverse of toRunCreate for everything the API echoes back. The run's project
 * carries over so the repeat lands in the same workdir.
 *
 * Environment variables are not on RunResponse — the backend does not hand them
 * back — so a re-run starts with those blank and the user re-enters any it needs.
 */
export function runToForm(run: RunResponse): RunForm {
  return {
    projectId: run.project_id ?? "",
    workflow: run.workflow,
    configfile: run.configfile ?? "",
    backendId: run.backend?.id ?? "",
    snakemakeArgs: (run.snakemake_args ?? []).join(" "),
    envVars: "",
    isPublic: run.visibility === "public",
  }
}

/** A field name the dialog can focus, so an error points at what to fix. */
export type RunFormField = keyof RunForm

export type RunFormResult =
  | { ok: true; body: RunCreate; workflow: string | null }
  | { ok: false; error: string; field: RunFormField }

/**
 * Build the request body. `pinnedWorkflow` is the project's already-pinned URL,
 * or null on its first run. A pinned project rejects a workflow that differs from
 * the pin, so the workflow is not sent on the run itself — it is returned
 * separately, for the caller to pin via a workspace first.
 */
export function toRunCreate(form: RunForm, pinnedWorkflow?: string | null): RunFormResult {
  if (!form.projectId) return { ok: false, error: "Select a project for this run", field: "projectId" }

  const pinned = !!pinnedWorkflow
  if (!pinned && !form.workflow.trim())
    return { ok: false, error: "Workflow repository URL is required", field: "workflow" }

  const env = parseKeyValues(form.envVars)
  if (env === null)
    return { ok: false, error: "Environment variables must be KEY=value lines", field: "envVars" }

  const snakemakeArgs = splitArgs(form.snakemakeArgs)
  return {
    ok: true,
    workflow: pinned ? null : form.workflow.trim(),
    body: {
      project_id: form.projectId,
      configfile: form.configfile.trim() || null,
      snakemake_args: snakemakeArgs.length ? snakemakeArgs : null,
      env_vars: Object.keys(env).length ? env : null,
      backend_id: form.backendId || null,
      visibility: form.isPublic ? "public" : "private",
    },
  }
}
