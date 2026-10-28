/**
 * Boards and chart ledgers (lkslab/pypsa-app#495, #496): the charts drawn for
 * one scope (a network's Results, a run's or planned run's Inputs), the plots
 * it could draw, and the Project report a board figure is sent to. The ledger
 * and board routes take the scope as query parameters, since a record path
 * holds slashes.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useEffect } from "react"
import { toast } from "sonner"
import { isScopeOnScreen, scopeSection, scopeTab, type BoardScope } from "@/lib/board-scope"
import { openTab, tabKey } from "@/stores/tabs"
import { noteBoard } from "@/stores/unseen"
import { queryClient } from "../query-client"
import { api, unwrap, unwrapVoid, type ReportResponse, type SeenKind } from "../client"
import { keys } from "./keys"
import { showApiError } from "./shared"

async function fetchBoard(projectId: string, scope: BoardScope) {
  return unwrap(
    await api.GET("/api/v1/projects/{project_id}/board", {
      params: { path: { project_id: projectId }, query: { kind: scope.kind, id: scope.id } },
    }),
  )
}

/** A scope's board, top first. */
export function useBoard(projectId: string | undefined, scope: BoardScope | undefined) {
  return useQuery({
    queryKey: keys.board(projectId, scope),
    queryFn: () => fetchBoard(projectId!, scope!),
    enabled: !!projectId && !!scope,
    staleTime: 30_000,
  })
}

const BOARD_WATCH_MS = 30_000

/**
 * Watch a scope's board for the tab strip's "new" badge: the same board query,
 * refetched every half minute while the scope's tab is mounted, each fetch
 * noted to the unseen store with whether its section is on screen. Seeded, ranked
 * and event boards have no push outside a turn, so this poll (and the
 * networks listing's) is how they reach the badge.
 */
export function useBoardWatch(projectId: string | undefined, scope: BoardScope): void {
  const { data, dataUpdatedAt } = useQuery({
    queryKey: keys.board(projectId, scope),
    queryFn: () => fetchBoard(projectId!, scope),
    enabled: !!projectId,
    staleTime: BOARD_WATCH_MS,
    refetchInterval: BOARD_WATCH_MS,
  })
  const key = tabKey(scopeTab(scope))
  // By the scope's fields, so a caller's fresh scope literal does not re-note.
  const { kind, id } = scope
  useEffect(() => {
    // A body that is not the board (a stubbed or mis-served route) notes nothing.
    if (!Array.isArray(data)) return
    const at = { kind, id }
    noteBoard(
      key,
      scopeSection(at),
      data.map((e) => e.id),
      isScopeOnScreen(at),
    )
    // Keyed on the fetch time: an unchanged refetch keeps the array's identity.
  }, [data, dataUpdatedAt, key, kind, id])
}

/** Every plot the scope can show, drawable or with the reason it is not. */
export function useLedger(projectId: string | undefined, scope: BoardScope | undefined, enabled = true) {
  return useQuery({
    queryKey: keys.ledger(projectId, scope),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/ledger", {
          params: { path: { project_id: projectId! }, query: { kind: scope!.kind, id: scope!.id } },
        }),
      ),
    enabled: enabled && !!projectId && !!scope,
    staleTime: 60_000,
  })
}

/**
 * Append a board figure to the Project report. The server does the append and
 * stamps the entry, so the board, the report and the project's contents (which
 * gain the report on its first send) are refetched. The toast's Open action
 * opens the report tab.
 */
export function useSendToReport(projectId: string, scope: BoardScope) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (entryId: string) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/boards/{entry_id}/report", {
          params: { path: { project_id: projectId, entry_id: entryId } },
        }),
      ),
    onSuccess: (sent) => {
      qc.invalidateQueries({ queryKey: keys.board(projectId, scope) })
      qc.invalidateQueries({ queryKey: keys.report(sent.report_id) })
      qc.invalidateQueries({ queryKey: keys.reports() })
      qc.invalidateQueries({ queryKey: keys.projectReport(projectId) })
      qc.invalidateQueries({ queryKey: keys.projectContents(projectId) })
      qc.invalidateQueries({ queryKey: keys.project(projectId) })
      toast.success("Sent to project report", {
        action: { label: "Open", onClick: () => openTab({ kind: "report", reportId: sent.report_id }) },
      })
    },
    onError: showApiError,
  })
}

/** Take an entry off its board. The board refetches, so no toast. */
export function useDeleteBoardEntry(projectId: string, scope: BoardScope) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (entryId: string) =>
      unwrapVoid(
        await api.DELETE("/api/v1/projects/{project_id}/boards/{entry_id}", {
          params: { path: { project_id: projectId, entry_id: entryId } },
        }),
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.board(projectId, scope) })
    },
    onError: showApiError,
  })
}

/** `(entry, kind)` pairs already reported this page life, so a re-render never repeats one. */
const seen = new Set<string>()

/**
 * Tell the decision log what the viewer did with a chart. Fire-and-forget: the
 * log is the ranker's feedback, so a failure changes nothing on screen and is
 * swallowed. Deduplicated per page life, since every mount would otherwise
 * report the same view again.
 */
export function postSeen(projectId: string, entryId: string, kind: SeenKind): void {
  const id = `${entryId}:${kind}`
  if (seen.has(id)) return
  seen.add(id)
  void api
    .POST("/api/v1/projects/{project_id}/boards/{entry_id}/seen", {
      params: { path: { project_id: projectId, entry_id: entryId } },
      body: { kind },
    })
    .catch(() => {})
}

/** Forget the dedup set, for tests. */
export function resetSeen(): void {
  seen.clear()
}

/**
 * Open the project's Project report as a tab. `GET /projects/{id}/report`
 * creates the report on its first call, so this is only ever reached from a
 * click, never a render path. A report the project did not list yet changes
 * the explorer and the project's `report_id`, so both refetch.
 */
export async function openProjectReport(projectId: string): Promise<ReportResponse> {
  const report = await queryClient.fetchQuery({
    queryKey: keys.projectReport(projectId),
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/projects/{project_id}/report", { params: { path: { project_id: projectId } } })),
    staleTime: 60_000,
  })
  queryClient.setQueryData(keys.report(report.id), report)
  void queryClient.invalidateQueries({ queryKey: keys.projectContents(projectId) })
  void queryClient.invalidateQueries({ queryKey: keys.project(projectId) })
  openTab({ kind: "report", reportId: report.id })
  return report
}
