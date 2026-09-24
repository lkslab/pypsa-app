/**
 * Query-key factories, one per cache-key shape used across lib/api/queries/*.
 * Every hook and mutation gets its key from here instead of writing the array
 * inline, so a key's shape is defined exactly once and a typo cannot silently
 * split a cache entry in two.
 *
 * The owner-facing and admin lists show the same networks and runs, so a write to
 * one is a write to both — invalidateNetworkLists and invalidateRunLists live
 * here too, rather than at each call site, where the admin one kept being the
 * one left out. A network write also moves the project outline the sidebar reads.
 */
import type { QueryClient } from "@tanstack/react-query"
import type { AdminSessionListParams } from "./admin"
import type { ComponentParams, FramesWindow, NetworkListParams } from "./networks"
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
  mapFrames: (
    networkId: string | undefined,
    carrier: string | undefined,
    step: "all" | "M" | "W" | "D" | "snapshot" | undefined,
    window: FramesWindow | null,
  ) => ["map-frames", networkId, carrier ?? "", step ?? "", window?.start ?? "", window?.end ?? ""],
  mapSnapshots: (networkId: string | undefined) => ["map-snapshots", networkId],
  mapSources: (networkId: string | undefined) => ["map-sources", networkId],
  mapValues: (
    networkId: string | undefined,
    component: string | undefined,
    source: string | undefined,
    step: "all" | "M" | "W" | "D" | "snapshot" | undefined,
    window: FramesWindow | null,
  ) => [
    "map-values",
    networkId,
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
  projectWorkspace: (id: string | undefined) => ["project", id, "workspace"],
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
  /** One search's results, nested under the member list its own invalidation also covers. */
  memberLookup: (id: string | undefined, q: string) => ["project", id, "members", "lookup", q],

  fsBrowse: (path: string | undefined) => ["fs-browse", path],

  reports: () => ["reports"],
  allReports: (filterQ: string | undefined) => ["reports", "all", filterQ ?? null],
  report: (reportId: string | undefined) => ["report", reportId],

  /** One rendered chart, for `usePlotRender`'s cache. A kind, a network and
   * its params fully determine a plot's option, so this is the whole key. */
  plot: (kind: string, networkId: string, params: Record<string, string>) => ["plot", kind, networkId, params],
  /** The plot registry's discovery payload, one list, no params. */
  plotKinds: () => ["plot-kinds"],

  runs: () => ["runs"],
  runsList: (params: RunListParams) => ["runs", params],
  run: (id: string | undefined) => ["run", id],
  runJobs: (id: string | undefined) => ["run", id, "jobs"],
  runConfig: (id: string | undefined) => ["run-config", id],
  runConfigDeviations: (id: string | undefined) => ["run", id, "config-deviations"],
  backends: () => ["backends"],

  tasks: () => ["tasks"],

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

  workflowCatalog: () => ["workflow-catalog"],
}

/**
 * Every project's outline, whatever its id: a network write moves it in exactly
 * one project, unknown to a rename or delete that holds only the network id.
 * A predicate rather than the `["project"]` root, which would also refetch
 * workdir trees, diffs and figures on every rename.
 */
export const invalidateProjectContents = (qc: QueryClient) =>
  qc.invalidateQueries({
    predicate: (q) => q.queryKey[0] === "project" && q.queryKey[2] === "contents",
  })

export const invalidateNetworkLists = (qc: QueryClient) => {
  qc.invalidateQueries({ queryKey: keys.networks() })
  qc.invalidateQueries({ queryKey: keys.adminNetworks() })
  // The sidebar's Networks category reads the project outline, not the list.
  invalidateProjectContents(qc)
}

export const invalidateRunLists = (qc: QueryClient) => {
  qc.invalidateQueries({ queryKey: keys.runs() })
  qc.invalidateQueries({ queryKey: keys.adminRuns() })
}

export const invalidateProjectLists = (qc: QueryClient) => {
  qc.invalidateQueries({ queryKey: keys.projects() })
}
