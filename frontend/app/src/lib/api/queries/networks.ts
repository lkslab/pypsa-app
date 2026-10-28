/**
 * Networks of a project, keyed by project-relative record path, their components,
 * and the map lens geometry.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { toast } from "sonner"
import { useNavigate } from "react-router"
import { tabKey, useTabStore } from "@/stores/tabs"
import { encodeUrlPath } from "@/lib/url-path"
import { runTask } from "../tasks"
import { api, unwrap, type NetworkEntry, type ProjectNetworkListResponse } from "../client"
import { keys } from "./keys"
import { showApiError } from "./shared"

/** How often the listing refetches while any network is still converting. */
const CONVERTING_POLL_MS = 2000

/** The project's listing as the server answers it, for `useProjectNetworks` and a one-off `fetchQuery`. */
export async function fetchProjectNetworks(projectId: string): Promise<ProjectNetworkListResponse> {
  return unwrap(
    await api.GET("/api/v1/projects/{project_id}/networks", { params: { path: { project_id: projectId } } }),
  )
}

/**
 * A project's networks, one entry per record or pending source file. Polls while
 * any entry converts, and drops the cached reads of an entry whose `version`
 * moved, so a reconverted record never shows its old content. The comparison
 * runs in the fetch itself, against the previous cached listing, so every
 * subscriber shares one check.
 */
export function useProjectNetworks(projectId: string | undefined, enabled = true) {
  const qc = useQueryClient()
  return useQuery<ProjectNetworkListResponse>({
    queryKey: keys.projectNetworks(projectId),
    queryFn: async () => {
      const next = await fetchProjectNetworks(projectId!)
      const before = qc.getQueryData<ProjectNetworkListResponse>(keys.projectNetworks(projectId))
      if (before) {
        const previous = new Map(before.data.map((n) => [n.path, n.version]))
        for (const n of next.data) {
          if (previous.has(n.path) && previous.get(n.path) !== n.version) {
            qc.invalidateQueries({ queryKey: keys.networkData(projectId, n.path) })
          }
        }
      }
      return next
    },
    enabled: enabled && !!projectId,
    staleTime: 10_000,
    refetchInterval: (query) =>
      query.state.data?.data.some((n) => n.state === "converting") ? CONVERTING_POLL_MS : false,
  })
}

/** One entry of a project's listing, or undefined while it loads or when the path names none. */
export function useProjectNetwork(projectId: string | undefined, path: string | undefined): NetworkEntry | undefined {
  const { data } = useProjectNetworks(projectId)
  return data?.data.find((n) => n.path === path)
}

/** One record's own detail, for the network page header and dimensions. */
export function useNetworkDetail(projectId: string | undefined, path: string | undefined) {
  return useQuery({
    queryKey: keys.networkDetail(projectId, path),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks/detail", {
          params: { path: { project_id: projectId! }, query: { path: path! } },
        }),
      ),
    enabled: !!projectId && !!path,
    staleTime: 60_000,
  })
}

/**
 * Delete an uploaded record. Workflow-produced and converted records follow
 * their source, so the sidebar offers this on uploads only.
 */
export function useDeleteNetwork() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ projectId, path }: { projectId: string; path: string }) =>
      unwrap(
        await api.DELETE("/api/v1/projects/{project_id}/networks", {
          params: { path: { project_id: projectId }, query: { path } },
        }),
      ),
    onSuccess: (_data, { projectId, path }) => {
      toast.success("Network deleted")
      qc.invalidateQueries({ queryKey: keys.projectNetworks(projectId) })
      qc.removeQueries({ queryKey: keys.networkData(projectId, path) })
      useTabStore.getState().closeTabInProject(projectId, tabKey({ kind: "network", path }))
    },
    onError: showApiError,
  })
}

/** What an upload task reports back: the new record's path, and the rename note when pypsa suffixed clashing names. */
type UploadResult = { data?: { path?: string; rename_note?: string | null } } | null

/** The source of an upload, a file or a URL, both scoped to a project. */
export type UploadSource = { file: File; projectId: string } | { url: string; projectId: string }

/**
 * A file and a URL are two sources for one operation: both run as background
 * tasks and both end in a listing refresh. The record shows up in the listing
 * as converting meanwhile, so no bookkeeping beyond the invalidation is needed.
 */
export function useUploadNetwork() {
  const qc = useQueryClient()
  const navigate = useNavigate()
  return useMutation({
    mutationFn: async (source: UploadSource) => {
      // The record lists as converting once the POST returns, so refresh the
      // listing then, not only when the task ends.
      const queued = async <R,>(post: () => Promise<R>): Promise<R> => {
        const response = await post()
        qc.invalidateQueries({ queryKey: keys.projectNetworks(source.projectId) })
        return response
      }
      if ("file" in source) {
        const form = new FormData()
        form.append("file", source.file)
        return runTask<UploadResult>(() =>
          queued(async () =>
            unwrap(
              // The generated type describes the multipart field, not the FormData
              // carrying it; openapi-fetch passes a FormData body through untouched.
              await api.POST("/api/v1/projects/{project_id}/networks/upload", {
                params: { path: { project_id: source.projectId } },
                body: form as unknown as { file: string },
              }),
            ),
          ),
        )
      }
      return runTask<UploadResult>(() =>
        queued(async () =>
          unwrap(
            await api.POST("/api/v1/projects/{project_id}/networks/upload-url", {
              params: { path: { project_id: source.projectId } },
              body: { url: source.url },
            }),
          ),
        ),
      )
    },
    onSuccess: (result, source) => {
      qc.invalidateQueries({ queryKey: keys.projectNetworks(source.projectId) })
      const path = result?.data?.path
      // Offered, not forced: the upload finishes long after the user moved on.
      // Address built inline: lib/open is built on this module, so importing it
      // back would cycle.
      toast.success("Network added", {
        description: result?.data?.rename_note ?? undefined,
        ...(path && {
          action: {
            label: "Open network",
            onClick: () =>
              navigate(`/projects/${source.projectId}/networks/${encodeUrlPath(path)}`),
          },
        }),
      })
    },
    onError: showApiError,
  })
}

// ---------- Components ----------

export interface ComponentParams {
  offset?: number
  limit?: number
  sort_by?: string
  sort_dir?: "asc" | "desc"
  search?: string
  /** Exact index match, for looking up one known element. */
  name_eq?: string
}

export function useComponentData(
  projectId: string | undefined,
  path: string | undefined,
  component: string | undefined,
  params: ComponentParams,
) {
  return useQuery({
    queryKey: keys.components(projectId, path, component, params),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks/components/{component_name}", {
          params: {
            path: { project_id: projectId!, component_name: component! },
            query: { ...params, path: path! },
          },
        }),
      ),
    enabled: !!projectId && !!path && !!component,
    placeholderData: keepPreviousData,
    staleTime: 60_000,
  })
}

// ---------- Map ----------

/**
 * One bus carrier's locations and branches for the map lens. Cached forever
 * per carrier, like useRunConfig, since the record behind it never changes
 * shape mid-session, so a stale cache is never wrong, only refetched by
 * carrier switches and cache eviction.
 */
export function useMapGeo(projectId: string | undefined, path: string | undefined, carrier: string | undefined) {
  return useQuery({
    queryKey: keys.mapGeo(projectId, path, carrier),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks/map", {
          params: { path: { project_id: projectId! }, query: { path: path!, carrier: carrier || undefined } },
        }),
      ),
    enabled: !!projectId && !!path,
    staleTime: Infinity,
  })
}

/**
 * One bus carrier's capacity statistics for the map lens. Cached forever per
 * carrier, same rationale as useMapGeo: the record behind it never changes
 * shape mid-session.
 */
export function useMapMetrics(projectId: string | undefined, path: string | undefined, carrier: string | undefined) {
  return useQuery({
    queryKey: keys.mapMetrics(projectId, path, carrier),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks/map/metrics", {
          params: { path: { project_id: projectId! }, query: { path: path!, carrier: carrier || undefined } },
        }),
      ),
    enabled: !!projectId && !!path,
    staleTime: Infinity,
  })
}

/**
 * The whole snapshot axis for the map lens' time strip, raw snapshots plus
 * the horizon, cached forever like useMapGeo - the axis itself never changes
 * shape mid-session.
 */
export function useMapSnapshots(projectId: string | undefined, path: string | undefined, enabled: boolean) {
  return useQuery({
    queryKey: keys.mapSnapshots(projectId, path),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks/map/snapshots", {
          params: { path: { project_id: projectId! }, query: { path: path! } },
        }),
      ),
    enabled: !!projectId && !!path && enabled,
    staleTime: Infinity,
  })
}

/** Inclusive start, exclusive end, in the record's own timestamp or position string form. */
export interface FramesWindow {
  start: string
  end: string
}

/**
 * One bus carrier's time-varying energy balance and flow for the map lens, at
 * a step and window the caller picks. keepPreviousData keeps the last frame
 * set drawn while a finer step loads, so a range zoom never blanks the map.
 */
export function useMapFrames(
  projectId: string | undefined,
  path: string | undefined,
  carrier: string | undefined,
  step: "all" | "M" | "W" | "D" | "snapshot" | undefined,
  window: FramesWindow | null,
  enabled: boolean,
) {
  return useQuery({
    queryKey: keys.mapFrames(projectId, path, carrier, step, window),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks/map/frames", {
          params: {
            path: { project_id: projectId! },
            query: { path: path!, carrier: carrier || undefined, step, start: window?.start, end: window?.end },
          },
        }),
      ),
    enabled: !!projectId && !!path && enabled,
    staleTime: Infinity,
    placeholderData: keepPreviousData,
  })
}

/**
 * The map source catalog for one network: every statistic and column the
 * encoding editor can bind to. Cached forever, same rationale as useMapGeo:
 * the record behind it never changes shape mid-session.
 */
export function useMapSources(projectId: string | undefined, path: string | undefined) {
  return useQuery({
    queryKey: keys.mapSources(projectId, path),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks/map/sources", {
          params: { path: { project_id: projectId! }, query: { path: path! } },
        }),
      ),
    enabled: !!projectId && !!path,
    staleTime: Infinity,
  })
}

/**
 * One source's values for one component, at a step and window the caller
 * picks. Cached forever like useMapFrames. `placeholderData` bridges a step
 * or window change (a scrub) with the last payload so it never blanks the
 * map mid-fetch, but scoped to the same network/component/source - a rebind
 * to a different column must not draw the old binding's numbers under the
 * new one while its own fetch is in flight (MapView's useLastDefined then
 * has nothing stale to paper over on a genuine rebind).
 */
export function useMapValues(
  projectId: string | undefined,
  path: string | undefined,
  component: string | undefined,
  source: string | undefined,
  step: "all" | "M" | "W" | "D" | "snapshot" | undefined,
  window: FramesWindow | null,
  enabled: boolean,
) {
  return useQuery({
    queryKey: keys.mapValues(projectId, path, component, source, step, window),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks/map/values", {
          params: {
            path: { project_id: projectId! },
            query: { path: path!, component: component!, source: source!, step, start: window?.start, end: window?.end },
          },
        }),
      ),
    enabled: !!projectId && !!path && !!component && !!source && enabled,
    staleTime: Infinity,
    placeholderData: (previousData, previousQuery) =>
      previousQuery &&
      previousQuery.queryKey[1] === projectId &&
      previousQuery.queryKey[2] === path &&
      previousQuery.queryKey[4] === (component ?? "") &&
      previousQuery.queryKey[5] === (source ?? "")
        ? previousData
        : undefined,
  })
}
