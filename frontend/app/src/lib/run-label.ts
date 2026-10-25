/** Repo name from a workflow URL, the run's fallback label. */
export const repoName = (workflow: string) => workflow.replace(/\.git$/, "").split("/").filter(Boolean).pop() ?? workflow

/** Basename of the config file, the run's label when it has one. */
export const runLabel = (configfile: string | null | undefined, workflow: string) =>
  configfile?.split("/").pop() || repoName(workflow)

/** A study's stage as its planned run's row and tab name it (lkslab/pypsa-app#496). */
export const PLANNED_STAGE_LABEL: Record<"scoping" | "pre-bundle" | "post-oracle", string> = {
  scoping: "Scoping",
  "pre-bundle": "Ready to submit",
  "post-oracle": "Results in",
}
