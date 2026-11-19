/**
 * Networks of a project, keyed by project-relative record path, their components,
 * and the map geometry.
 */
import {
  keepPreviousData,
  queryOptions,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query"
import { toast } from "sonner"
import type { paths } from "../schema"
import { api, unwrap } from "../client"
import type {
  MapTarget,
  NetworkEntry,
  ProjectNetworkListResponse,
  SourceEntry,
  Step,
} from "../types"
import { gated, showApiError, type ReadOptions } from "./shared"

/** The version a cached read of a record is keyed on; null while the record has none. */
type Version = string | null

export const networkKeys = {
  /** A project's network listing. */
  list: (projectId: string | undefined) => ["project-networks", projectId] as const,
  /** Every network read of one project, for dropping a whole project's caches. */
  project: (projectId: string | undefined) => ["network-data", projectId] as const,
  /** Every read of one record across its versions, for dropping a deleted record's caches. */
  record: (projectId: string | undefined, path: string | undefined) =>
    ["network-data", projectId, path] as const,
  /** Every read of one version of one network record; a reconversion moves `version`, so it gets a fresh key. */
  data: (projectId: string | undefined, path: string | undefined, version: Version) =>
    ["network-data", projectId, path, version] as const,
  detail: (projectId: string | undefined, path: string | undefined, version: Version) =>
    [...networkKeys.data(projectId, path, version), "detail"] as const,
  components: (
    projectId: string | undefined,
    path: string | undefined,
    version: Version,
    component: string | undefined,
    params: ComponentParams,
  ) => [...networkKeys.data(projectId, path, version), "components", component, params] as const,
  mapGeo: (
    projectId: string | undefined,
    path: string | undefined,
    version: Version,
    carrier: string | undefined,
  ) => [...networkKeys.data(projectId, path, version), "map-geo", carrier ?? ""] as const,
  mapSnapshots: (projectId: string | undefined, path: string | undefined, version: Version) =>
    [...networkKeys.data(projectId, path, version), "map-snapshots"] as const,
  mapSources: (
    projectId: string | undefined,
    path: string | undefined,
    version: Version,
    carrier: string | undefined,
  ) => [...networkKeys.data(projectId, path, version), "map-sources", carrier ?? ""] as const,
  /** One source's values at one step and window, the whole request as one hashed object. */
  mapValues: (params: MapValuesKey) =>
    [
      ...networkKeys.data(params.projectId, params.path, params.version),
      "map-values",
      params,
    ] as const,
}

/** How often the listing refetches while any network is still converting. */
const CONVERTING_POLL_MS = 2000

export const projectNetworksQuery = (projectId: string | undefined) =>
  queryOptions({
    queryKey: networkKeys.list(projectId),
    queryFn: async ({ signal }): Promise<ProjectNetworkListResponse> =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks", {
          signal,
          params: { path: { project_id: projectId! } },
        }),
      ),
    enabled: !!projectId,
    staleTime: 10_000,
  })

/** A project's networks, one entry per record or pending source file. Polls while any entry converts. */
export function useProjectNetworks(projectId: string | undefined, opts?: ReadOptions) {
  const query = projectNetworksQuery(projectId)
  return useQuery({
    ...query,
    refetchInterval: (q) =>
      q.state.data?.data.some((n) => n.state === "converting") ? CONVERTING_POLL_MS : false,
    ...gated(query, opts),
  })
}

/** One entry of a project's listing, or undefined while it loads or when the path names none. */
export function useProjectNetwork(
  projectId: string | undefined,
  path: string | undefined,
  opts?: ReadOptions,
): NetworkEntry | undefined {
  const { data } = useProjectNetworks(projectId, opts)
  return data?.data.find((n) => n.path === path)
}

/**
 * The listing's view of one record: its `version` keys every read of the record,
 * and the reads wait for the listing, so a reconverted record fetches under a new
 * key instead of showing its old content. A failed listing throws from the read's
 * own component (or not, with `throwOnError: false`), since the gated read would
 * otherwise sit idle with no error.
 */
export function useRecordVersion(
  projectId: string | undefined,
  path: string | undefined,
  opts?: ReadOptions,
) {
  const listing = useProjectNetworks(
    projectId,
    opts?.throwOnError === undefined ? undefined : { throwOnError: opts.throwOnError },
  )
  const version = listing.data?.data.find((n) => n.path === path)?.version ?? null
  return { ready: listing.isSuccess, version }
}

export const networkDetailQuery = (
  projectId: string | undefined,
  path: string | undefined,
  version: Version,
) =>
  queryOptions({
    queryKey: networkKeys.detail(projectId, path, version),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks/detail", {
          signal,
          params: { path: { project_id: projectId! }, query: { path: path! } },
        }),
      ),
    enabled: !!projectId && !!path,
    staleTime: 60_000,
  })

/** One record's own detail, for the network page header and dimensions. */
export function useNetworkDetail(
  projectId: string | undefined,
  path: string | undefined,
  opts?: ReadOptions,
) {
  const { ready, version } = useRecordVersion(projectId, path, opts)
  const query = networkDetailQuery(projectId, path, version)
  return useQuery({
    ...query,
    ...gated(query, opts, ready),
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
      qc.invalidateQueries({ queryKey: networkKeys.list(projectId) })
      qc.resetQueries({ queryKey: networkKeys.record(projectId, path) })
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
      qc.invalidateQueries({ queryKey: networkKeys.list(source.projectId) })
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

export const componentDataQuery = (
  projectId: string | undefined,
  path: string | undefined,
  version: Version,
  component: string | undefined,
  params: ComponentParams,
) =>
  queryOptions({
    queryKey: networkKeys.components(projectId, path, version, component, params),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks/components/{component_name}", {
          signal,
          params: {
            path: { project_id: projectId!, component_name: component! },
            query: { ...params, path: path! },
          },
        }),
      ),
    enabled: !!projectId && !!path && !!component,
    staleTime: 60_000,
  })

export function useComponentData(
  projectId: string | undefined,
  path: string | undefined,
  component: string | undefined,
  params: ComponentParams,
  opts?: ReadOptions,
) {
  const { ready, version } = useRecordVersion(projectId, path, opts)
  const query = componentDataQuery(projectId, path, version, component, params)
  return useQuery({ ...query, placeholderData: keepPreviousData, ...gated(query, opts, ready) })
}

// ---------- Map ----------

/**
 * One bus carrier's locations and branches for the map. Cached forever
 * per carrier, like useRunConfig, since the record behind it never changes
 * shape mid-session, so a stale cache is never wrong, only refetched by
 * carrier switches and cache eviction.
 */
export const mapGeoQuery = (
  projectId: string | undefined,
  path: string | undefined,
  version: Version,
  carrier: string | undefined,
) =>
  queryOptions({
    queryKey: networkKeys.mapGeo(projectId, path, version, carrier),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks/map", {
          signal,
          params: {
            path: { project_id: projectId! },
            query: { path: path!, carrier: carrier || undefined },
          },
        }),
      ),
    enabled: !!projectId && !!path,
    staleTime: Infinity,
  })

export function useMapGeo(
  projectId: string | undefined,
  path: string | undefined,
  carrier: string | undefined,
  opts?: ReadOptions,
) {
  const { ready, version } = useRecordVersion(projectId, path, opts)
  const query = mapGeoQuery(projectId, path, version, carrier)
  return useQuery({ ...query, ...gated(query, opts, ready) })
}

/**
 * The whole snapshot axis for the map's time strip, raw snapshots plus
 * the horizon, cached forever like useMapGeo - the axis itself never changes
 * shape mid-session.
 */
export const mapSnapshotsQuery = (
  projectId: string | undefined,
  path: string | undefined,
  version: Version,
) =>
  queryOptions({
    queryKey: networkKeys.mapSnapshots(projectId, path, version),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks/map/snapshots", {
          signal,
          params: { path: { project_id: projectId! }, query: { path: path! } },
        }),
      ),
    enabled: !!projectId && !!path,
    staleTime: Infinity,
  })

export function useMapSnapshots(
  projectId: string | undefined,
  path: string | undefined,
  opts?: ReadOptions,
) {
  const { ready, version } = useRecordVersion(projectId, path, opts)
  const query = mapSnapshotsQuery(projectId, path, version)
  return useQuery({ ...query, ...gated(query, opts, ready) })
}

type ValuesQuery = NonNullable<
  paths["/api/v1/projects/{project_id}/networks/map/values"]["get"]["parameters"]["query"]
>
/** Inclusive start, exclusive end, in the record's own timestamp or position string form. */
export interface TimeWindow {
  start: NonNullable<ValuesQuery["start"]>
  end: NonNullable<ValuesQuery["end"]>
}

/** Everything one `map/values` request varies on; `networkKeys.mapValues` hashes it whole. */
export interface MapValuesKey {
  projectId: string | undefined
  path: string | undefined
  version: Version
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
    a.version === b.version &&
    a.carrier === b.carrier &&
    a.target === b.target &&
    a.source?.ref === b.source?.ref
  )
}

export const mapSourcesQuery = (
  projectId: string | undefined,
  path: string | undefined,
  version: Version,
  carrier: string | undefined,
) =>
  queryOptions({
    queryKey: networkKeys.mapSources(projectId, path, version, carrier),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks/map/sources", {
          signal,
          params: {
            path: { project_id: projectId! },
            query: { path: path!, carrier: carrier || undefined },
          },
        }),
      ),
    enabled: !!projectId && !!path,
    staleTime: Infinity,
  })

/** The map source catalog for one network and bus carrier, cached forever like `useMapGeo`. */
export function useMapSources(
  projectId: string | undefined,
  path: string | undefined,
  carrier: string | undefined,
  opts?: ReadOptions,
) {
  const { ready, version } = useRecordVersion(projectId, path, opts)
  const query = mapSourcesQuery(projectId, path, version, carrier)
  return useQuery({ ...query, ...gated(query, opts, ready) })
}

export const mapValuesQuery = (
  params: MapValuesKey,
  target: MapTarget,
  step: Step | undefined,
  window: TimeWindow | null,
) =>
  queryOptions({
    queryKey: networkKeys.mapValues(params),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks/map/values", {
          signal,
          params: {
            path: { project_id: params.projectId! },
            query: {
              path: params.path!,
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
    enabled: !!params.projectId && !!params.path && !!params.source,
    staleTime: Infinity,
  })

/** One source's values for a target at a step and window, bridging a time move but never a source change with `placeholderData`. */
export function useMapValues(
  projectId: string | undefined,
  path: string | undefined,
  carrier: string | undefined,
  target: MapTarget,
  source: Pick<SourceEntry, "ref" | "kind"> | undefined,
  step: Step | undefined,
  window: TimeWindow | null,
  opts?: ReadOptions,
) {
  const { ready, version } = useRecordVersion(projectId, path, opts)
  const params: MapValuesKey = {
    projectId,
    path,
    version,
    carrier: source?.kind === "statistic" ? carrier || undefined : undefined,
    target,
    source: source && { ref: source.ref, kind: source.kind },
    step,
    window,
  }
  const query = mapValuesQuery(params, target, step, window)
  return useQuery({
    ...query,
    placeholderData: (previousData, previousQuery) =>
      previousQuery && sameSource(previousQuery.queryKey[5], params) ? previousData : undefined,
    ...gated(query, opts, ready),
  })
}
