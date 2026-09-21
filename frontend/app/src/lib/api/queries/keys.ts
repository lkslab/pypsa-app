/**
 * Query-key factories, one per cache-key shape used across lib/api/queries/*.
 * Every hook and mutation gets its key from here instead of writing the array
 * inline, so a key's shape is defined exactly once and a typo cannot silently
 * split a cache entry in two.
 *
 * The owner-facing and admin lists show the same networks and runs, so a write to
 * one is a write to both — invalidateNetworkLists and invalidateRunLists live
 * here too, rather than at each call site, where the admin one kept being the
 * one left out.
 */
import type { QueryClient } from "@tanstack/react-query"
import type { AdminSessionListParams } from "./admin"
import type { ComponentParams, NetworkListParams } from "./networks"
import type { ProjectListParams } from "./projects"
import type { RunListParams } from "./runs"

export const keys = {
  version: () => ["version"],

  networks: () => ["networks"],
  networksList: (params: NetworkListParams) => ["networks", params],
  network: (id: string | undefined) => ["network", id],
  components: (networkId: string | undefined, component: string | undefined, params: ComponentParams) => [
    "components",
    networkId,
    component,
    params,
  ],
  mapGeo: (networkId: string | undefined, carrier: string | undefined) => [
    "map-geo",
    networkId,
    carrier ?? "",
  ],
  mapMetrics: (networkId: string | undefined, carrier: string | undefined) => [
    "map-metrics",
    networkId,
    carrier ?? "",
  ],

  projects: () => ["projects"],
  projectsList: (params: ProjectListParams) => ["projects", params],
  project: (id: string | undefined) => ["project", id],
  /** Every per-project query, across every id — the assign menu's blast radius. */
  projectRoot: () => ["project"],
  projectContents: (id: string | undefined) => ["project", id, "contents"],
  projectWorkspace: (id: string | undefined) => ["project", id, "workspace"],
  projectWorkdir: (projectId: string | undefined, path: string) => ["project", projectId, "workdir", path],
  /** The whole workdir tree of one project, every directory at once. */
  projectWorkdirRoot: (projectId: string) => ["project", projectId, "workdir"],
  /** One workdir file's text. Under the workdir root, so a tree refresh refreshes open files too. */
  projectWorkdirFile: (projectId: string | undefined, path: string) => ["project", projectId, "workdir", path, "text"],
  projectDiff: (projectId: string | undefined) => ["project", projectId, "diff"],
  projectDiffFile: (
    projectId: string | undefined,
    path: string | undefined,
    from: string | undefined,
    to: string | undefined,
  ) => ["project", projectId, "diff-file", path, from, to],
  projectConfigDeviations: (projectId: string | undefined, configfile: string | undefined) => [
    "project",
    projectId,
    "config-deviations",
    configfile,
  ],
  projectMembers: (id: string | undefined) => ["project", id, "members"],
  /** One search's results, nested under the member list its own invalidation also covers. */
  memberLookup: (id: string | undefined, q: string) => ["project", id, "members", "lookup", q],

  fsBrowse: (path: string | undefined) => ["fs-browse", path],

  reports: () => ["reports"],
  networkReports: (networkId: string | undefined) => ["reports", networkId],
  allReports: (filterQ: string | undefined) => ["reports", "all", filterQ ?? null],
  report: (reportId: string | undefined) => ["report", reportId],

  runs: () => ["runs"],
  runsList: (params: RunListParams) => ["runs", params],
  run: (id: string | undefined) => ["run", id],
  runJobs: (id: string | undefined) => ["run", id, "jobs"],
  runConfig: (id: string | undefined) => ["run-config", id],
  runConfigDeviations: (id: string | undefined) => ["run", id, "config-deviations"],
  backends: () => ["backends"],

  adminNetworks: () => ["admin", "networks"],
  adminNetworksList: (params: NetworkListParams) => ["admin", "networks", params],
  adminRuns: () => ["admin", "runs"],
  adminRunsList: (params: RunListParams) => ["admin", "runs", params],
  adminUsers: () => ["admin", "users"],
  adminBackends: () => ["admin", "backends"],
  adminSessions: () => ["admin", "sessions"],
  adminSessionsList: (params: AdminSessionListParams) => ["admin", "sessions", params],
  adminProjects: () => ["admin", "projects"],
  adminProjectsList: (params: ProjectListParams) => ["admin", "projects", params],

  agentSessions: () => ["agent-sessions"],
  agentSessionsList: (filterQ: string | undefined) => ["agent-sessions", filterQ ?? null],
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
}

export const invalidateNetworkLists = (qc: QueryClient) => {
  qc.invalidateQueries({ queryKey: keys.networks() })
  qc.invalidateQueries({ queryKey: keys.adminNetworks() })
}

export const invalidateRunLists = (qc: QueryClient) => {
  qc.invalidateQueries({ queryKey: keys.runs() })
  qc.invalidateQueries({ queryKey: keys.adminRuns() })
}

export const invalidateProjectLists = (qc: QueryClient) => {
  qc.invalidateQueries({ queryKey: keys.projects() })
}
