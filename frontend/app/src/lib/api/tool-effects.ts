/**
 * One table from a tool call's name to the query keys its result stales,
 * given the turn's context (which session, project and bound report it ran
 * in). `useAgentTurn` applies it on every `tool-result` event instead of the
 * chat pane guessing per tool which cache entries a call might have touched.
 * Every key comes from the shared registry (`./queries/keys.ts`), never
 * an inline array, and an unknown tool name invalidates nothing. Subagent
 * dispatch tools wait for the dispatcher registry (empty on main by design),
 * so they carry no row here yet.
 */
import { keys } from "./queries/keys"

export interface ToolEffectContext {
  sessionId: string
  projectId?: string
  boundReportId?: string | null
}

type QueryKeys = readonly (readonly unknown[])[]

export function toolEffectKeys(name: string, ctx: ToolEffectContext): QueryKeys {
  const { sessionId, projectId, boundReportId } = ctx
  switch (name) {
    case "snakemake":
    case "run_config":
    case "ensure_baseline":
    case "submit_bundle":
      return [
        keys.runs(),
        keys.adminRuns(),
        keys.agentSession(sessionId),
        ...(projectId ? [keys.projectContents(projectId)] : []),
      ]
    case "clone_workflow":
      return projectId
        ? [keys.workflowStatus(projectId), keys.agentSession(sessionId)]
        : [keys.agentSession(sessionId)]
    case "write_file":
    case "edit_file":
      return projectId ? [keys.projectWorkdirRoot(projectId)] : []
    case "write_artifact":
    case "edit_artifact":
    case "save_report":
    case "add_finding":
    case "replace_finding":
    case "remove_finding":
      return [
        boundReportId ? keys.report(boundReportId) : keys.reportRoot(),
        ...(projectId ? [keys.projectContents(projectId)] : []),
      ]
    case "create_figure":
    case "regenerate_figure":
    case "attach_figure":
      return projectId ? [keys.projectFigures(projectId)] : []
    case "promote_network":
      return [
        keys.networks(),
        keys.adminNetworks(),
        ...(projectId ? [keys.projectContents(projectId)] : []),
      ]
    case "activate_agent":
    case "monitor":
      return [keys.agentSession(sessionId)]
    default:
      return []
  }
}
