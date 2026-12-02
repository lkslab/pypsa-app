/** The data card's model: what kind a workdir path is and what state its file is in. */
import { useMemo } from "react"
import { useQueries } from "@tanstack/react-query"
import { gated, useProjectNetworks, workdirDirQuery, workdirPollInterval } from "@/lib/api/queries"
import { isNotFound } from "@/lib/api/errors"
import type { RunJob, WorkdirEntry } from "@/lib/api/types"

export type FileKind = "network" | "grid" | "geometry" | "table" | "figure" | "log" | "other"
export type CardState = "ready" | "fetching" | "remote" | "not_produced" | "pending" | "missing"

export interface DataFile {
  path: string
  kind: FileKind
  state: CardState
  size: number | null
  /** Bytes on the hub and the total of a fetch, null unless fetching. */
  bytesDone: number | null
  bytesTotal: number | null
  /** The snakemake job id that writes this file, when the run knows one. */
  producer: number | null
  gist: string
}

export const dirName = (path: string) => path.split("/").slice(0, -1).join("/")
export const baseName = (path: string) => path.split("/").at(-1) ?? path

const GEOMETRY_DIRS = new Set(["shapes", "geo"])

export function fileKind(path: string, networkPaths: ReadonlySet<string>): FileKind {
  if (networkPaths.has(path)) return "network"
  const parts = path.toLowerCase().split("/")
  const name = parts.at(-1) ?? ""
  const ext = name.includes(".") ? name.slice(name.lastIndexOf(".") + 1) : ""
  const underGeo = parts.slice(0, -1).some((p) => GEOMETRY_DIRS.has(p))
  if (underGeo && ["geojson", "gpkg", "shp", "parquet"].includes(ext)) return "geometry"
  if (["nc", "zarr", "tif"].includes(ext)) return "grid"
  if (["csv", "parquet", "xlsx"].includes(ext)) return "table"
  if (["png", "svg", "pdf", "html"].includes(ext)) return "figure"
  if (ext === "log") return "log"
  return "other"
}

const KIND_LABEL: Record<FileKind, string> = {
  network: "Network",
  grid: "Grid",
  geometry: "Geometry",
  table: "Table",
  figure: "Figure",
  log: "Log",
  other: "File",
}

export const kindLabel = (kind: FileKind) => KIND_LABEL[kind]

function stateOf(
  entry: WorkdirEntry | undefined,
  producer: RunJob | undefined,
  live: boolean,
): CardState {
  if (entry) {
    if (entry.state === "present") return "ready"
    if (entry.state === "filling") return "fetching"
    return "remote"
  }
  if (producer?.status === "FAILED") return "not_produced"
  if (producer?.status === "QUEUED" || producer?.status === "RUNNING") {
    // Once the run is over, a producer that never finished never will: same as a failed one.
    return live ? "pending" : "not_produced"
  }
  return "missing"
}

/** The cards' data for `paths`: one shared directory query per distinct directory.
 * A path's producer is the job in `jobs` that lists it among its outputs. */
export function useDataFiles(
  projectId: string | undefined,
  paths: string[],
  opts: { jobs: RunJob[]; live: boolean },
): DataFile[] {
  const { jobs, live } = opts
  const producerOf = useMemo(() => {
    const map = new Map<string, RunJob>()
    for (const j of jobs) for (const path of j.outputs ?? []) map.set(path, j)
    return map
  }, [jobs])
  const { data: listing } = useProjectNetworks(projectId)
  const networkPaths = useMemo(
    () => new Set((listing?.data ?? []).filter((n) => n.state === "ready").map((n) => n.path)),
    [listing],
  )
  const dirs = useMemo(() => [...new Set(paths.map(dirName))], [paths])
  const listings = useQueries({
    queries: dirs.map((dir) => ({
      ...workdirDirQuery(projectId, dir),
      refetchInterval: (q: Parameters<typeof workdirPollInterval>[1]) =>
        workdirPollInterval(live, q),
      ...gated(workdirDirQuery(projectId, dir)),
      // A directory no job has written yet answers 404, which reads as empty here.
      throwOnError: (error: Error, query: { state: { data: unknown } }) =>
        !isNotFound(error) && query.state.data === undefined,
    })),
  })
  const entries = new Map<string, WorkdirEntry>()
  for (const q of listings) for (const e of q.data?.entries ?? []) entries.set(e.path, e)

  return paths.map((path) => {
    const kind = fileKind(path, networkPaths)
    const entry = entries.get(path)
    const producerJob = producerOf.get(path)
    const state = stateOf(entry, producerJob, live)
    const size = entry?.size ?? null
    const fetching = state === "fetching"
    const bytesTotal = fetching ? (entry?.bytes_total ?? size) : null
    const bytesDone = fetching ? (entry?.bytes_done ?? 0) : null
    return {
      path,
      kind,
      state,
      size,
      bytesDone,
      bytesTotal,
      producer: producerJob?.snakemake_job_id ?? null,
      gist: KIND_LABEL[kind],
    }
  })
}
