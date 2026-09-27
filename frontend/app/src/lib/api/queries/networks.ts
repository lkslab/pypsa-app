/**
 * Networks, their components, and the map lens geometry.
 */
import { keepPreviousData, useMutation, useMutationState, useQuery, useQueryClient } from "@tanstack/react-query"
import { toast } from "sonner"
import { useNavigate } from "react-router"
import { closeDeletedTab } from "@/stores/tabs"
import { runTask } from "../tasks"
import { api, unwrap, type NetworkListResponse } from "../client"
import { invalidateNetworkLists, keys } from "./keys"
import { showApiError } from "./shared"

export interface NetworkListParams {
  offset?: number
  limit?: number
  sort_by?: string
  sort_dir?: "asc" | "desc"
  filter_q?: string
}

/** Params for consumers that just need names (tab strip, palette) — one shared cache entry. */
export const NETWORK_NAME_LOOKUP: NetworkListParams = {
  limit: 100,
  sort_by: "created_at",
  sort_dir: "desc",
}

export function useNetworks(params: NetworkListParams, enabled = true) {
  return useQuery<NetworkListResponse>({
    queryKey: keys.networksList(params),
    queryFn: async () => unwrap(await api.GET("/api/v1/networks/", { params: { query: params } })),
    enabled,
    placeholderData: keepPreviousData,
    staleTime: 60_000,
  })
}

/** Query options for one network by id, shared so useNetwork's cache entry and the import toast's one-shot fetch cannot drift apart. */
function networkQuery(id: string | undefined) {
  return {
    queryKey: keys.network(id),
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/networks/{network_id}", { params: { path: { network_id: id! } } })),
  }
}

export function useNetwork(id: string | undefined) {
  return useQuery({
    ...networkQuery(id),
    enabled: !!id,
    staleTime: 60_000,
  })
}

export function useUpdateNetwork() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, ...body }: { id: string; name?: string | null }) =>
      unwrap(
        await api.PATCH("/api/v1/networks/{network_id}", {
          params: { path: { network_id: id } },
          body,
        }),
      ),
    onSuccess: (_data, { id }) => {
      qc.invalidateQueries({ queryKey: keys.network(id) })
      invalidateNetworkLists(qc)
    },
    onError: showApiError,
  })
}

/**
 * Delete a network from either the owner or the admin surface. Both lists show
 * the same network and its tab now points at nothing, so the invalidations and
 * the tab close live here rather than at each call site.
 */
export function useDeleteNetwork() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, admin }: { id: string; admin?: boolean }) =>
      admin
        ? unwrap(
            await api.DELETE("/api/v1/admin/networks/{network_id}", {
              params: { path: { network_id: id } },
            }),
          )
        : unwrap(
            await api.DELETE("/api/v1/networks/{network_id}", { params: { path: { network_id: id } } }),
          ),
    onSuccess: (_data, { id }) => {
      toast.success("Network deleted")
      invalidateNetworkLists(qc)
      closeDeletedTab({ kind: "network", networkId: id })
    },
    onError: showApiError,
  })
}

/** What an import task reports back. The id is what lets us open the network. */
type ImportResult = { data?: { network_id?: string } } | null

/** What `useImportNetwork` takes, a file or a URL, both scoped to a project. */
export type ImportSource = { file: File; projectId: string } | { url: string; projectId: string }

/**
 * Groups every `useImportNetwork` call under one key, so `usePendingImports`
 * can read them back from mutation state rather than a query.
 */
export const NETWORK_IMPORT_KEY = ["networks", "import"] as const

/**
 * A file and a URL are two sources for one operation: both run as background
 * tasks and both end in the same invalidation. An import can take half an hour,
 * so the caller fires and forgets — these callbacks live on the hook rather than
 * the mutate call, which is what lets them outlive the dialog that started them.
 */
export function useImportNetwork() {
  const qc = useQueryClient()
  const navigate = useNavigate()
  return useMutation({
    mutationKey: NETWORK_IMPORT_KEY,
    mutationFn: async (source: ImportSource) => {
      if ("file" in source) {
        const form = new FormData()
        form.append("file", source.file)
        form.append("project_id", source.projectId)
        return runTask<ImportResult>(async () =>
          unwrap(
            // The generated type describes the multipart field, not the FormData
            // carrying it; openapi-fetch passes a FormData body through untouched.
            await api.POST("/api/v1/networks/", {
              body: form as unknown as { file: string; project_id: string },
            }),
          ),
        )
      }
      return runTask<ImportResult>(async () =>
        unwrap(
          await api.POST("/api/v1/networks/from-url", {
            body: { url: source.url, project_id: source.projectId },
          }),
        ),
      )
    },
    onSuccess: (result) => {
      invalidateNetworkLists(qc)
      const id = result?.data?.network_id
      // Offered, not forced: the import finishes long after the user moved on,
      // so stealing focus with a navigation would interrupt whatever they do now.
      // The network's project is resolved on click rather than eagerly, so a
      // late import that nobody opens never pays for the extra request.
      toast.success(
        "Network imported",
        id
          ? {
              action: {
                label: "Open network",
                onClick: () => {
                  void qc
                    .fetchQuery(networkQuery(id))
                    // Path built inline rather than through lib/open's projectPath:
                    // that module is built on this one, so importing it back here
                    // would cycle.
                    .then((network) => navigate(`/projects/${network.project_id}/networks/${network.id}`))
                    .catch(showApiError)
                },
              },
            }
          : undefined,
      )
    },
    onError: showApiError,
  })
}

/** A pending import's file name, or a URL's last non-empty path segment. Any
 *  query string or fragment (e.g. a signed URL's `?token=…`) is stripped
 *  first, so it never leaks into the sidebar row. */
function importLabel(source: ImportSource): string {
  if ("file" in source) return source.file.name
  const bare = source.url.split(/[?#]/)[0]
  const trimmed = bare.replace(/\/+$/, "")
  const idx = trimmed.lastIndexOf("/")
  return idx === -1 ? trimmed : trimmed.slice(idx + 1)
}

/**
 * In-flight imports for one project, read from mutation state rather than a
 * query result, so a started-but-not-yet-invalidated import still shows as a
 * row. Backs the sidebar explorer's pending Networks rows.
 */
export function usePendingImports(projectId: string | undefined): { key: string; label: string }[] {
  const pending = useMutationState({
    filters: { mutationKey: NETWORK_IMPORT_KEY, status: "pending" },
    select: (mutation) => ({
      id: mutation.mutationId,
      variables: mutation.state.variables as ImportSource | undefined,
    }),
  })
  return pending
    .filter((m): m is { id: number; variables: ImportSource } => !!m.variables && m.variables.projectId === projectId)
    .map((m) => ({ key: `import-${m.id}`, label: importLabel(m.variables) }))
}

/** Adopts a `.nc` file where it lies, local mode only. No copy, no task, resolves with the network itself. */
export function useRegisterNetwork() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ path, projectId }: { path: string; projectId: string }) =>
      unwrap(await api.POST("/api/v1/networks/register", { body: { path, project_id: projectId } })),
    onSuccess: () => {
      toast.success("Network registered")
      invalidateNetworkLists(qc)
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

export function useComponentData(networkId: string | undefined, component: string | undefined, params: ComponentParams) {
  return useQuery({
    queryKey: keys.components(networkId, component, params),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/networks/{network_id}/components/{component_name}", {
          params: {
            path: { network_id: networkId!, component_name: component! },
            query: params,
          },
        }),
      ),
    enabled: !!networkId && !!component,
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
export function useMapGeo(networkId: string | undefined, carrier: string | undefined) {
  return useQuery({
    queryKey: keys.mapGeo(networkId, carrier),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/networks/{network_id}/map", {
          params: { path: { network_id: networkId! }, query: { carrier: carrier || undefined } },
        }),
      ),
    enabled: !!networkId,
    staleTime: Infinity,
  })
}

/**
 * One bus carrier's capacity statistics for the map lens. Cached forever per
 * carrier, same rationale as useMapGeo: the record behind it never changes
 * shape mid-session.
 */
export function useMapMetrics(networkId: string | undefined, carrier: string | undefined) {
  return useQuery({
    queryKey: keys.mapMetrics(networkId, carrier),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/networks/{network_id}/map/metrics", {
          params: { path: { network_id: networkId! }, query: { carrier: carrier || undefined } },
        }),
      ),
    enabled: !!networkId,
    staleTime: Infinity,
  })
}

/**
 * The whole snapshot axis for the map lens' time strip, raw snapshots plus
 * the horizon, cached forever like useMapGeo - the axis itself never changes
 * shape mid-session.
 */
export function useMapSnapshots(networkId: string | undefined, enabled: boolean) {
  return useQuery({
    queryKey: keys.mapSnapshots(networkId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/networks/{network_id}/map/snapshots", {
          params: { path: { network_id: networkId! } },
        }),
      ),
    enabled: !!networkId && enabled,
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
  networkId: string | undefined,
  carrier: string | undefined,
  step: "all" | "M" | "W" | "D" | "snapshot" | undefined,
  window: FramesWindow | null,
  enabled: boolean,
) {
  return useQuery({
    queryKey: keys.mapFrames(networkId, carrier, step, window),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/networks/{network_id}/map/frames", {
          params: {
            path: { network_id: networkId! },
            query: { carrier: carrier || undefined, step, start: window?.start, end: window?.end },
          },
        }),
      ),
    enabled: !!networkId && enabled,
    staleTime: Infinity,
    placeholderData: keepPreviousData,
  })
}

/**
 * The map source catalog for one network: every statistic and column the
 * encoding editor can bind to. Cached forever, same rationale as useMapGeo:
 * the record behind it never changes shape mid-session.
 */
export function useMapSources(networkId: string | undefined) {
  return useQuery({
    queryKey: keys.mapSources(networkId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/networks/{network_id}/map/sources", {
          params: { path: { network_id: networkId! } },
        }),
      ),
    enabled: !!networkId,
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
  networkId: string | undefined,
  component: string | undefined,
  source: string | undefined,
  step: "all" | "M" | "W" | "D" | "snapshot" | undefined,
  window: FramesWindow | null,
  enabled: boolean,
) {
  return useQuery({
    queryKey: keys.mapValues(networkId, component, source, step, window),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/networks/{network_id}/map/values", {
          params: {
            path: { network_id: networkId! },
            query: { component: component!, source: source!, step, start: window?.start, end: window?.end },
          },
        }),
      ),
    enabled: !!networkId && !!component && !!source && enabled,
    staleTime: Infinity,
    placeholderData: (previousData, previousQuery) =>
      previousQuery &&
      previousQuery.queryKey[1] === networkId &&
      previousQuery.queryKey[2] === (component ?? "") &&
      previousQuery.queryKey[3] === (source ?? "")
        ? previousData
        : undefined,
  })
}
