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
  /** A project's whole figure list, the Figure slash item's picker. Distinct from
   *  `projectFigure`'s per-bundle key below, so listing and reading one bundle
   *  invalidate independently. */
  projectFigures: (projectId: string | undefined) => ["project", projectId, "figures"],
  projectFigure: (projectId: string | undefined, figureId: string | undefined) => [
    "project",
    projectId,
    "figure",
    figureId,
  ],
  projectFigureMeta: (projectId: string | undefined, figureId: string | undefined) => [
    "project",
    projectId,
    "figure",
    figureId,
    "meta",
  ],
  /** One stored chart's rendered response (recipe call, networks, spec). */
  chart: (chartId: string | undefined) => ["chart", chartId],
  /** A project's chart list, the Chart slash item's picker. */
  projectCharts: (projectId: string | undefined) => ["project", projectId, "charts"],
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

  /** One rendered chart, for `usePlotRender`'s cache. A kind, a network and
   * its params fully determine a plot's option, so this is the whole key. */
  plot: (kind: string, projectId: string, path: string, params: Record<string, string>) => [
    ...keys.networkData(projectId, path),
    "plot",
    kind,
    params,
  ],
  /** The plot registry's discovery payload, one list, no params. */
  plotKinds: () => ["plot-kinds"],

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
  agentCall: (sessionId: string | undefined, callId: string) => ["agent-call", sessionId, callId],
  agentKnowledge: (sessionId: string | undefined, path: string, query: string) => [
    "agent-knowledge",
    sessionId,
    path,
    query,
  ],
  agentFigureGallery: () => ["agent-figure-gallery"],
  agentFigure: (sessionId: string | undefined, figureId: string | undefined) => [
    "agent-figure",
    sessionId,
    figureId,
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
