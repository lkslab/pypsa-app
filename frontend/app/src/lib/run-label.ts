/** Repo name from a workflow URL, the run's fallback label. */
export const repoName = (workflow: string) => workflow.replace(/\.git$/, "").split("/").filter(Boolean).pop() ?? workflow

/** A bundle run's configfile, `.pypsa-app/sessions/<session>/runs/<n>/config.yaml`: `<n>` numbers the submission. */
const BUNDLE_RUN_CONFIG = /(?:^|\/)\.pypsa-app\/sessions\/[^/]+\/runs\/(\d+)\/config\.yaml$/

/**
 * The run's label: "Run <n>" for a study's bundle run, whose configfile is the
 * same `config.yaml` under every submission, else the config file's basename,
 * else the workflow's repo name.
 */
export const runLabel = (configfile: string | null | undefined, workflow: string) => {
  const bundle = configfile?.match(BUNDLE_RUN_CONFIG)
  if (bundle) return `Run ${bundle[1]}`
  return configfile?.split("/").pop() || repoName(workflow)
}

/** A study's stage as its planned run's row and tab name it (lkslab/pypsa-app#496). */
export const PLANNED_STAGE_LABEL: Record<"scoping" | "pre-bundle" | "post-oracle", string> = {
  scoping: "Scoping",
  "pre-bundle": "Ready to submit",
  "post-oracle": "Results in",
}
