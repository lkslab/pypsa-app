/**
 * The new-run form's fields and the translation into a RunCreate body. Kept out
 * of the dialog because the interesting part is the parsing — blank means "not
 * set", one textarea is KEY=value lines, three more are one-item-per-line — and
 * none of it needs a rendered component to be checked.
 */
import type { RunCreate, RunResponse } from "@/lib/api/client"

export interface RunForm {
  workflow: string
  gitRef: string
  configfile: string
  backendId: string
  snakemakeArgs: string
  envVars: string
  importNetworks: string
  cacheKey: string
  cacheDirs: string
  isPublic: boolean
}

export const EMPTY_RUN_FORM: RunForm = {
  workflow: "",
  gitRef: "",
  configfile: "",
  backendId: "",
  snakemakeArgs: "",
  envVars: "",
  importNetworks: "",
  cacheKey: "",
  cacheDirs: "",
  isPublic: false,
}

/** Trimmed non-empty lines; `null` when there are none, which the API reads as unset. */
function lines(text: string): string[] | null {
  const out = text
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean)
  return out.length ? out : null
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
 * inverse of toRunCreate for everything the API echoes back; git_ref rather than
 * git_sha, so re-running follows the branch the way the original launch did.
 *
 * Environment variables are not on RunResponse — the backend does not hand them
 * back — so a re-run starts with those blank and the user re-enters any it needs.
 */
export function runToForm(run: RunResponse): RunForm {
  return {
    workflow: run.workflow,
    gitRef: run.git_ref ?? "",
    configfile: run.configfile ?? "",
    backendId: run.backend?.id ?? "",
    snakemakeArgs: (run.snakemake_args ?? []).join(" "),
    envVars: "",
    importNetworks: (run.import_networks ?? []).join("\n"),
    cacheKey: run.cache?.key ?? "",
    cacheDirs: (run.cache?.dirs ?? []).join("\n"),
    isPublic: run.visibility === "public",
  }
}

/** A field name the dialog can focus, so an error points at what to fix. */
export type RunFormField = keyof RunForm

export type RunFormResult =
  | { ok: true; body: RunCreate }
  | { ok: false; error: string; field: RunFormField }

export function toRunCreate(form: RunForm): RunFormResult {
  if (!form.workflow.trim())
    return { ok: false, error: "Workflow repository URL is required", field: "workflow" }

  const env = parseKeyValues(form.envVars)
  if (env === null)
    return { ok: false, error: "Environment variables must be KEY=value lines", field: "envVars" }

  const cacheDirs = lines(form.cacheDirs)
  // Half a cache spec caches nothing. Silently dropping it turns a 20-minute run
  // into a 3-hour one, so it is an error rather than a default.
  if (form.cacheKey.trim() && !cacheDirs)
    return { ok: false, error: "Add at least one cache directory, or clear the cache key", field: "cacheDirs" }
  if (!form.cacheKey.trim() && cacheDirs)
    return { ok: false, error: "Add a cache key, or clear the cache directories", field: "cacheKey" }

  const snakemakeArgs = splitArgs(form.snakemakeArgs)
  return {
    ok: true,
    body: {
      workflow: form.workflow.trim(),
      git_ref: form.gitRef.trim() || null,
      configfile: form.configfile.trim() || null,
      snakemake_args: snakemakeArgs.length ? snakemakeArgs : null,
      env_vars: Object.keys(env).length ? env : null,
      import_networks: lines(form.importNetworks),
      // A key without directories caches nothing, so both have to be present.
      cache: form.cacheKey.trim() && cacheDirs ? { key: form.cacheKey.trim(), dirs: cacheDirs } : null,
      backend_id: form.backendId || null,
      visibility: form.isPublic ? "public" : "private",
    },
  }
}
