/**
 * Results boards and chart ledgers (lkslab/pypsa-app#495): the charts drawn
 * for one network, the catalogue plots it could draw, and the Project report
 * a board figure is sent to. The ledger and board routes take the record path
 * as a query parameter, since paths hold slashes.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useEffect } from "react"
import { toast } from "sonner"
import { isTabVisible, openTab, tabKey } from "@/stores/tabs"
import { noteBoard } from "@/stores/unseen"
import { queryClient } from "../query-client"
import { api, unwrap, unwrapVoid, type ReportResponse, type SeenKind } from "../client"
import { keys } from "./keys"
import { showApiError } from "./shared"

/** The network's Results board, top first. */
export function useBoard(projectId: string | undefined, path: string | undefined) {
  return useQuery({
    queryKey: keys.board(projectId, path),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks/board", {
          params: { path: { project_id: projectId! }, query: { path: path! } },
        }),
      ),
    enabled: !!projectId && !!path,
    staleTime: 30_000,
  })
}

const BOARD_WATCH_MS = 30_000

/**
 * Watch a network's board for the tab strip's "new" badge: the same board
 * query, refetched every half minute while a tab for the network is mounted,
 * each fetch noted to the unseen store with whether the tab is on screen.
 * Seeded and event boards have no push outside a turn, so this poll (and the
 * networks listing's) is how they reach the badge.
 */
export function useBoardWatch(projectId: string | undefined, path: string): void {
  const { data, dataUpdatedAt } = useQuery({
    queryKey: keys.board(projectId, path),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks/board", {
          params: { path: { project_id: projectId! }, query: { path } },
        }),
      ),
    enabled: !!projectId,
    staleTime: BOARD_WATCH_MS,
    refetchInterval: BOARD_WATCH_MS,
  })
  useEffect(() => {
    // A body that is not the board (a stubbed or mis-served route) notes nothing.
    if (!Array.isArray(data)) return
    const key = tabKey({ kind: "network", path })
    noteBoard(
      key,
      data.map((e) => e.id),
      isTabVisible(key),
    )
    // Keyed on the fetch time: an unchanged refetch keeps the array's identity.
  }, [data, dataUpdatedAt, path])
}

/** Every catalogue plot over the network, drawable or with the reason it is not. */
export function useLedger(projectId: string | undefined, path: string | undefined, enabled = true) {
  return useQuery({
    queryKey: keys.ledger(projectId, path),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks/ledger", {
          params: { path: { project_id: projectId! }, query: { path: path! } },
        }),
      ),
    enabled: enabled && !!projectId && !!path,
    staleTime: 60_000,
  })
}

/**
 * Append a board figure to the Project report. The server does the append and
 * stamps the entry, so the board, the report and the project's contents (which
 * gain the report on its first send) are refetched. The toast's Open action
 * opens the report tab.
 */
export function useSendToReport(projectId: string, path: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (entryId: string) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/boards/{entry_id}/report", {
          params: { path: { project_id: projectId, entry_id: entryId } },
        }),
      ),
    onSuccess: (sent) => {
      qc.invalidateQueries({ queryKey: keys.board(projectId, path) })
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
export function useDeleteBoardEntry(projectId: string, path: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (entryId: string) =>
      unwrapVoid(
        await api.DELETE("/api/v1/projects/{project_id}/boards/{entry_id}", {
          params: { path: { project_id: projectId, entry_id: entryId } },
        }),
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.board(projectId, path) })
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
