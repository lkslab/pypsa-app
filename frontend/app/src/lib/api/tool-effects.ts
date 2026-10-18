/**
 * The query keys each resource a tool touched stales, given the turn's context
 * (which session, project and bound report it ran in). The backend declares
 * what a tool touches at registration and carries it on every `tool-result`
 * event; `useAgentTurn` turns that list into invalidations through
 * `effectKeys`, so neither the chat pane nor this file guesses per tool name.
 * Every key comes from the shared registry (`./queries/keys.ts`), never an
 * inline array.
 */
import type { Resource } from "./client"
import { keys } from "./queries/keys"

export interface ToolEffectContext {
  sessionId: string
  projectId?: string
  boundReportId?: string | null
}

export type QueryKeys = readonly (readonly unknown[])[]

export const resourceKeys = {
  runs: () => [keys.runs(), keys.adminRuns()],
  session: (ctx) => [keys.agentSession(ctx.sessionId)],
  "project-contents": (ctx) => (ctx.projectId ? [keys.projectContents(ctx.projectId)] : []),
  workflow: (ctx) => (ctx.projectId ? [keys.workflowStatus(ctx.projectId)] : []),
  workdir: (ctx) => (ctx.projectId ? [keys.projectWorkdirRoot(ctx.projectId)] : []),
  networks: (ctx) => (ctx.projectId ? [keys.projectNetworks(ctx.projectId)] : []),
  reports: (ctx) => [ctx.boundReportId ? keys.report(ctx.boundReportId) : keys.reportRoot(), keys.reports()],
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
