/** The query keys each touched resource stales, given the turn's session and project. */
import type { Resource } from "./client"
import { keys } from "./queries/keys"

export interface ToolEffectContext {
  sessionId: string
  projectId?: string
}

export type QueryKeys = readonly (readonly unknown[])[]

export const resourceKeys = {
  // A dispatched bundle also ends the project's planned run.
  runs: (ctx) => [keys.runs(), keys.adminRuns(), ...(ctx.projectId ? [keys.plannedRun(ctx.projectId)] : [])],
  session: (ctx) => [keys.agentSession(ctx.sessionId)],
  "project-contents": (ctx) => (ctx.projectId ? [keys.projectContents(ctx.projectId)] : []),
  workflow: (ctx) => (ctx.projectId ? [keys.workflowStatus(ctx.projectId)] : []),
  workdir: (ctx) => (ctx.projectId ? [keys.projectWorkdirRoot(ctx.projectId)] : []),
  networks: (ctx) => (ctx.projectId ? [keys.projectNetworks(ctx.projectId)] : []),
  // A session binds no report, so a report write stales every open report.
  reports: () => [keys.reportRoot(), keys.reports()],
  boards: (ctx) => (ctx.projectId ? [keys.projectBoards(ctx.projectId)] : []),
} satisfies Record<Resource, (ctx: ToolEffectContext) => QueryKeys>

/** The union of each touched resource's keys, deduplicated by key identity. */
export function effectKeys(touched: readonly Resource[], ctx: ToolEffectContext): QueryKeys {
  const seen = new Set<string>()
  const out: (readonly unknown[])[] = []
  for (const resource of touched) {
    for (const key of resourceKeys[resource](ctx)) {
      const id = JSON.stringify(key)
      if (seen.has(id)) continue
      seen.add(id)
      out.push(key)
    }
  }
  return out
}
