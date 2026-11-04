/**
 * Networks of a project, keyed by project-relative record path, their components,
 * and the map geometry.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { toast } from "sonner"
import type { paths } from "../schema"
import {
  api,
  isNotFound,
  unwrap,
  type MapTarget,
  type NetworkEntry,
  type ProjectNetworkListResponse,
  type SourceEntry,
  type Step,
} from "../client"
import { keys } from "./keys"
import { showApiError } from "./shared"

/** A project's network listing as a plain read, for the `@` picker. */
export async function fetchProjectNetworks(projectId: string, signal?: AbortSignal): Promise<NetworkEntry[]> {
  const { data } = unwrap(
    await api.GET("/api/v1/projects/{project_id}/networks", { signal, params: { path: { project_id: projectId } } }),
  )
  return data
}

/** How often the listing refetches while any network is still converting. */
const CONVERTING_POLL_MS = 2000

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
      const next = unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks", { params: { path: { project_id: projectId! } } }),
      )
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
    retry: (count, error) => !isNotFound(error) && count < 1,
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
      qc.resetQueries({ queryKey: keys.networkData(projectId, path) })
    },
    onError: showApiError,
  })
}

/** The source of an upload, a file or a URL, both scoped to a project. */
export type UploadSource = { file: File; projectId: string } | { url: string; projectId: string }

/**
 * A file and a URL are two sources for one operation: the POST answers 202 with
 * the converting entry, and the listing's converting poll carries it from there.
 */
export function useUploadNetwork() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (source: UploadSource): Promise<NetworkEntry> => {
      if ("file" in source) {
        const form = new FormData()
        form.append("file", source.file)
        return unwrap(
          // The generated type describes the multipart field, not the FormData
          // carrying it; openapi-fetch passes a FormData body through untouched.
          await api.POST("/api/v1/projects/{project_id}/networks/upload", {
            params: { path: { project_id: source.projectId } },
            body: form as unknown as { file: string },
          }),
        )
      }
      return unwrap(
        await api.POST("/api/v1/projects/{project_id}/networks/upload-url", {
          params: { path: { project_id: source.projectId } },
          body: { url: source.url },
        }),
      )
    },
    onSuccess: (entry, source) => {
      qc.invalidateQueries({ queryKey: keys.projectNetworks(source.projectId) })
      // No "Open network" action: the record path is unknown until the
      // reconcile publishes it.
      toast.success("Upload received", {
        description: `${entry.name} is converting; it appears in the sidebar when ready.`,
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
 * One bus carrier's locations and branches for the map. Cached forever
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
 * The whole snapshot axis for the map's time strip, raw snapshots plus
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

type ValuesQuery = NonNullable<paths["/api/v1/projects/{project_id}/networks/map/values"]["get"]["parameters"]["query"]>
/** Inclusive start, exclusive end, in the record's own timestamp or position string form. */
export interface TimeWindow {
  start: NonNullable<ValuesQuery["start"]>
  end: NonNullable<ValuesQuery["end"]>
}

/** Everything one `map/values` request varies on; `keys.mapValues` hashes it whole. */
export interface MapValuesKey {
  projectId: string | undefined
  path: string | undefined
  /** The carrier a statistic is keyed on; an attribute has none. */
  carrier: string | undefined
  target: MapTarget
  source: Pick<SourceEntry, "ref" | "kind"> | undefined
  step: Step | undefined
  window: TimeWindow | null
}

/** Whether two requests read the same source of the same network, so one's frame can stand in for the other while it loads. */
function sameSource(a: MapValuesKey, b: MapValuesKey): boolean {
  return (
    a.projectId === b.projectId &&
    a.path === b.path &&
    a.carrier === b.carrier &&
    a.target === b.target &&
    a.source?.ref === b.source?.ref
  )
}

/** The map source catalog for one network and bus carrier, cached forever like `useMapGeo`. */
export function useMapSources(projectId: string | undefined, path: string | undefined, carrier: string | undefined) {
  return useQuery({
    queryKey: keys.mapSources(projectId, path, carrier),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks/map/sources", {
          params: { path: { project_id: projectId! }, query: { path: path!, carrier: carrier || undefined } },
        }),
      ),
    enabled: !!projectId && !!path,
    staleTime: Infinity,
  })
}

/** One source's values for a target at a step and window, bridging a time move but never a source change with `placeholderData`. */
export function useMapValues(
  projectId: string | undefined,
  path: string | undefined,
  carrier: string | undefined,
  target: MapTarget,
  source: Pick<SourceEntry, "ref" | "kind"> | undefined,
  step: Step | undefined,
  window: TimeWindow | null,
  enabled: boolean,
) {
  const params: MapValuesKey = {
    projectId,
    path,
    carrier: source?.kind === "statistic" ? carrier || undefined : undefined,
    target,
    source: source && { ref: source.ref, kind: source.kind },
    step,
    window,
  }
  return useQuery({
    queryKey: keys.mapValues(params),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks/map/values", {
          params: {
            path: { project_id: projectId! },
            query: {
              path: path!,
              carrier: params.carrier,
              target,
              source: params.source!.ref,
              step,
              start: window?.start,
              end: window?.end,
            },
          },
        }),
      ),
    enabled: !!projectId && !!path && !!params.source && enabled,
    staleTime: Infinity,
    placeholderData: (previousData, previousQuery) =>
      previousQuery && sameSource(previousQuery.queryKey[4], params) ? previousData : undefined,
  })
}
