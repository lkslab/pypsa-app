/**
 * Query-key factories, one per cache-key shape used across lib/api/queries/*.
 * Every hook and mutation gets its key from here instead of writing the array
 * inline, so a key's shape is defined exactly once and a typo cannot silently
 * split a cache entry in two.
 *
 * The owner-facing and admin lists show the same runs, so a write to one is a
 * write to both, and `invalidateRunLists` lives here instead of at each call site.
 */
import type { QueryClient } from "@tanstack/react-query"
import type { BoardScope } from "@/lib/board-scope"
import type { AdminSessionListParams } from "./admin"
import type { AdminFeedbackListParams } from "./feedback"
import type { ComponentParams, FramesWindow } from "./networks"
import type { ProjectListParams } from "./projects"
import type { RunListParams } from "./runs"

export const keys = {
  version: () => ["version"],

  /** A project's network listing. */
  projectNetworks: (projectId: string | undefined) => ["project-networks", projectId],
  /** Every read of one network record, so a reconversion drops them all with one invalidation. */
  networkData: (projectId: string | undefined, path: string | undefined) => ["network-data", projectId, path],
  /** Every network read of one project, for dropping a whole project's caches. */
  projectNetworkData: (projectId: string | undefined) => ["network-data", projectId],
  networkDetail: (projectId: string | undefined, path: string | undefined) => [
    ...keys.networkData(projectId, path),
    "detail",
  ],
  components: (
    projectId: string | undefined,
    path: string | undefined,
    component: string | undefined,
    params: ComponentParams,
  ) => [...keys.networkData(projectId, path), "components", component, params],
  mapGeo: (projectId: string | undefined, path: string | undefined, carrier: string | undefined) => [
    ...keys.networkData(projectId, path),
    "map-geo",
    carrier ?? "",
  ],
  mapMetrics: (projectId: string | undefined, path: string | undefined, carrier: string | undefined) => [
    ...keys.networkData(projectId, path),
    "map-metrics",
    carrier ?? "",
  ],
  mapFrames: (
    projectId: string | undefined,
    path: string | undefined,
    carrier: string | undefined,
    step: "all" | "M" | "W" | "D" | "snapshot" | undefined,
    window: FramesWindow | null,
  ) => [
    ...keys.networkData(projectId, path),
    "map-frames",
    carrier ?? "",
    step ?? "",
    window?.start ?? "",
    window?.end ?? "",
  ],
  mapSnapshots: (projectId: string | undefined, path: string | undefined) => [
    ...keys.networkData(projectId, path),
    "map-snapshots",
  ],
  mapSources: (projectId: string | undefined, path: string | undefined) => [
    ...keys.networkData(projectId, path),
    "map-sources",
  ],
  mapValues: (
    projectId: string | undefined,
    path: string | undefined,
    component: string | undefined,
    source: string | undefined,
    step: "all" | "M" | "W" | "D" | "snapshot" | undefined,
    window: FramesWindow | null,
  ) => [
    ...keys.networkData(projectId, path),
    "map-values",
    component ?? "",
    source ?? "",
    step ?? "",
    window?.start ?? "",
    window?.end ?? "",
  ],

  projects: () => ["projects"],
  projectsList: (params: ProjectListParams) => ["projects", params],
  project: (id: string | undefined) => ["project", id],
  /** Every per-project query, across every id — the assign menu's blast radius. */
  projectRoot: () => ["project"],
  projectContents: (id: string | undefined) => ["project", id, "contents"],
  projectWorkdir: (projectId: string | undefined, path: string) => ["project", projectId, "workdir", path],
  /** The whole workdir tree of one project, every directory at once. */
  projectWorkdirRoot: (projectId: string) => ["project", projectId, "workdir"],
  /** One workdir file's own inline content, distinct from a directory listing. */
  projectWorkdirFile: (projectId: string | undefined, path: string | undefined) => [
    "project",
    projectId,
    "workdir-file",
    path,
  ],
  projectMembers: (id: string | undefined) => ["project", id, "members"],
  /** One inline definition's render, `canonicalJSON` of the definition. */
  chartRender: (projectId: string | undefined, definition: string | undefined) => ["chart-render", projectId, definition],
  /** One search's results, nested under the member list its own invalidation also covers. */
  memberLookup: (id: string | undefined, q: string) => ["project", id, "members", "lookup", q],

  fsBrowse: (path: string | undefined) => ["fs-browse", path],

  reports: () => ["reports"],
  allReports: (filterQ: string | undefined) => ["reports", "all", filterQ ?? null],
  report: (reportId: string | undefined) => ["report", reportId],
  /** Every open report's own query, across every id — a session not yet bound
   * to a report cannot say which one its save_report or edit_report wrote. */
  reportRoot: () => ["report"],
  reportOutputs: (reportId: string | undefined) => ["report", reportId, "outputs"],
  /** The project's one Project report, read through `GET /projects/{id}/report`. */
  projectReport: (projectId: string | undefined) => ["project", projectId, "report"],

  /** Every board and chart ledger of one project, the `boards` tool effect's blast radius. */
  projectBoards: (projectId: string | undefined) => ["boards", projectId],
  /** One scope's board: a network's Results, a run's or planned run's Inputs. */
  board: (projectId: string | undefined, scope: BoardScope | undefined) => [
    "boards",
    projectId,
    "board",
    scope?.kind,
    scope?.id,
  ],
  /** One scope's chart ledger: every plot it can show, drawable or why not. */
  ledger: (projectId: string | undefined, scope: BoardScope | undefined) => [
    "boards",
    projectId,
    "ledger",
    scope?.kind,
    scope?.id,
  ],
  /** The run the project's open study plans, before it is submitted. */
  plannedRun: (projectId: string | undefined) => ["project", projectId, "planned-run"],

  runs: () => ["runs"],
  runsList: (params: RunListParams) => ["runs", params],
  run: (id: string | undefined) => ["run", id],
  runJobs: (id: string | undefined) => ["run", id, "jobs"],
  runConfig: (id: string | undefined) => ["run-config", id],
  runConfigDeviations: (id: string | undefined) => ["run", id, "config-deviations"],
  backends: () => ["backends"],

  adminRuns: () => ["admin", "runs"],
  adminRunsList: (params: RunListParams) => ["admin", "runs", params],
  adminUsers: () => ["admin", "users"],
  adminBackends: () => ["admin", "backends"],
  adminSessions: () => ["admin", "sessions"],
  adminSessionsList: (params: AdminSessionListParams) => ["admin", "sessions", params],
  adminProjects: () => ["admin", "projects"],
  adminProjectsList: (params: ProjectListParams) => ["admin", "projects", params],
  adminFeedback: () => ["admin", "feedback"],
  adminFeedbackList: (params: AdminFeedbackListParams) => ["admin", "feedback", params],

  agentSessions: () => ["agent-sessions"],
  agentSessionsList: (filterQ: string | undefined) => ["agent-sessions", filterQ ?? null],
  // Nested under the list prefix so every existing invalidateQueries(agentSessions())
  // site also covers a single session's own detail fetch.
  agentSession: (id: string | undefined) => ["agent-sessions", "detail", id],
  agentMessages: (sessionId: string | undefined) => ["agent-messages", sessionId],
  agentArtifact: (sessionId: string | undefined, name: string) => ["agent-artifact", sessionId, name],
  agentTools: (sessionId: string | undefined) => ["agent-tools", sessionId],
  agentSubagents: (sessionId: string | undefined) => ["agent-subagents", sessionId],
  figureDecisions: (sessionId: string | undefined) => ["figure-decisions", sessionId],
  agentCall: (sessionId: string | undefined, callId: string) => ["agent-call", sessionId, callId],
  agentKnowledge: (sessionId: string | undefined, path: string, query: string) => [
    "agent-knowledge",
    sessionId,
    path,
    query,
  ],

  agentLLMSettings: () => ["settings", "agent-llm"],
  agentModels: () => ["settings", "agent-models"],

  workflowStatus: (projectId: string) => ["projects", projectId, "workflow"],
}

export const invalidateRunLists = (qc: QueryClient) => {
  qc.invalidateQueries({ queryKey: keys.runs() })
  qc.invalidateQueries({ queryKey: keys.adminRuns() })
}

export const invalidateProjectLists = (qc: QueryClient) => {
  qc.invalidateQueries({ queryKey: keys.projects() })
}
