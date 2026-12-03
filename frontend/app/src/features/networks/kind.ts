import { createElement, lazy, useMemo } from "react"
import { CircleAlert, Play, Trash2, Upload } from "lucide-react"
import { RunStatusDot } from "@/components/run-status"
import { PypsaIcon } from "@/components/PypsaIcon"
import { Spinner } from "@/components/ui/spinner"
import { MAP_FIELDS, MAP_SCRATCH } from "./map/fields"
import { TABLES_SCRATCH } from "./tables/scratch"
import { NETWORK_FIELDS } from "./fields"
import type { NetworkEntry, RunListResponse } from "@/lib/api/types"
import {
  useNetworkDetail,
  useProjectNetwork,
  useProjectNetworks,
  useProjectRuns,
} from "@/lib/api/queries"
import { runLabel } from "@/lib/run-label"
import { networkFileName, networkFolder } from "@/lib/network-path"
import { encodeUrlPath } from "@/lib/url-path"
import { useAuth } from "@/stores/auth"
import { showDialog } from "@/stores/dialogs"
import type { ExplorerCtx, ExplorerGroupSpec, RowMenuItem, TabKind } from "@/workspace"

type RunListItem = RunListResponse["data"][number]

/** The runs list the run groups are built from; `runs` stays undefined while `pending` or after a failed fetch. */
export type NetworkGroupSource = {
  enabled: boolean
  pending: boolean
  runs: readonly RunListItem[] | undefined
}

export type NetworkDescriptor = { kind: "network"; path: string; projectId: string }

/** Percent-decoding that leaves a malformed escape as typed rather than throwing on a hand-edited URL. */
function safeDecode(value: string): string {
  try {
    return decodeURIComponent(value)
  } catch (e) {
    if (e instanceof URIError) return value
    throw e
  }
}

/** The folders workflows and uploads write networks to, listed first and in this order. */
const KNOWN_FOLDERS = ["results/networks", "resources/networks", "networks"]

/** Entries grouped by folder: the known folders first, any other alphabetically, each keeping listing order. */
function orderNetworks(entries: readonly NetworkEntry[]): NetworkEntry[] {
  const rank = (folder: string) => {
    const i = KNOWN_FOLDERS.indexOf(folder)
    return i === -1 ? KNOWN_FOLDERS.length : i
  }
  return [...entries].sort((a, b) => {
    const fa = networkFolder(a.path)
    const fb = networkFolder(b.path)
    return rank(fa) - rank(fb) || (fa < fb ? -1 : fa > fb ? 1 : 0)
  })
}

/** The folder groups of loose networks, then one foldable group per producing run, newest first. */
function networkGroups(
  items: readonly NetworkEntry[],
  source: NetworkGroupSource | undefined,
  ctx: ExplorerCtx,
): ExplorerGroupSpec[] | null {
  if (source?.enabled && source.pending) return null
  const runs = source?.runs ?? []
  const folders = [
    ...new Set(items.filter((n) => !n.run_id).map((n) => networkFolder(n.path))),
  ].map((folder): ExplorerGroupSpec => ({
    id: `folder:${folder}`,
    label: folder,
    foldable: false,
    defaultFolded: false,
  }))
  const known = new Map(runs.map((r, i) => [r.id, i]))
  const runIds = [...new Set(items.flatMap((n) => n.run_id ?? []))]
  const unknownRank = runs.length
  runIds.sort((a, b) => (known.get(a) ?? unknownRank) - (known.get(b) ?? unknownRank))
  const runGroups = runIds.map((runId, i): ExplorerGroupSpec => {
    const run = runs[known.get(runId) ?? -1]
    return {
      id: `run:${runId}`,
      label: run ? runLabel(run.configfile, run.workflow) : `Run ${runId.slice(0, 8)}`,
      foldable: true,
      defaultFolded: i > 0,
      icon: run
        ? createElement(RunStatusDot, { status: run.status, cancelling: run.cancelling })
        : undefined,
      menu: source?.enabled
        ? [
            {
              label: "Open run",
              icon: Play,
              onSelect: () => ctx.open({ kind: "run", runId, projectId: ctx.projectId }),
            },
          ]
        : undefined,
    }
  })
  return [...folders, ...runGroups]
}

export const NETWORK_KIND = {
  id: "network",
  segment: "networks",
  isDescriptor: (v): v is NetworkDescriptor =>
    !!v &&
    typeof v === "object" &&
    (v as { kind?: unknown }).kind === "network" &&
    typeof (v as { path?: unknown }).path === "string" &&
    typeof (v as { projectId?: unknown }).projectId === "string",
  key: (desc) => desc.path,
  encodeId: (desc) => encodeUrlPath(desc.path),
  decodeId: (raw, projectId) => {
    const path = safeDecode(raw)
    return path ? { kind: "network", path, projectId } : null
  },
  fields: NETWORK_FIELDS,
  sections: [
    {
      id: "results",
      label: "Results",
      unseenLabel: "New results",
      fields: [],
      component: lazy(() => import("./sections").then((m) => ({ default: m.ResultsSection }))),
    },
    {
      id: "map",
      label: "Map",
      fields: MAP_FIELDS,
      scratch: MAP_SCRATCH,
      component: lazy(() => import("./sections").then((m) => ({ default: m.MapSection }))),
    },
    {
      id: "tables",
      label: "Tables",
      fields: [],
      scratch: TABLES_SCRATCH,
      component: lazy(() => import("./sections").then((m) => ({ default: m.TablesSection }))),
    },
  ],
  defaultSection: () => "results",
  content: lazy(() => import("./NetworkTab")),
  // Lazy: the kind imports @/workspace as types only.
  Watch: lazy(() => import("./BoardWatch")),
  Icon: PypsaIcon,
  // The path names the tab until the listing says better, so a restored tab never flashes a placeholder.
  useName: (desc) =>
    useProjectNetwork(desc.projectId, desc.path, { throwOnError: false })?.name ||
    networkFileName(desc.path),
  useOwner: (desc) => {
    const { data } = useNetworkDetail(desc.projectId, desc.path)
    return { projectId: data ? desc.projectId : undefined }
  },
  references: true,
  explorer: {
    label: "Networks",
    order: 1,
    useList: (projectId) => {
      const { data } = useProjectNetworks(projectId)
      const entries = data?.data
      const items = useMemo(() => entries && orderNetworks(entries), [entries])
      const { runsEnabled } = useAuth()
      const { data: runs, isPending } = useProjectRuns(projectId, { enabled: runsEnabled })
      const runList = runs?.data
      const pending = runsEnabled && isPending
      const groupSource = useMemo(
        (): NetworkGroupSource => ({ enabled: runsEnabled, pending, runs: runList }),
        [runsEnabled, pending, runList],
      )
      return { items, groupSource }
    },
    groupsOf: networkGroups,
    rowOf: (n, projectId) => ({
      desc: { kind: "network", path: n.path, projectId },
      label: n.name,
      group: n.run_id ? `run:${n.run_id}` : `folder:${networkFolder(n.path)}`,
      minor: !!n.run_id && networkFolder(n.path) !== "results/networks",
      icon:
        n.state === "converting"
          ? createElement(Spinner, { delay: 0, className: "size-3.5" })
          : n.state === "failed"
            ? createElement(CircleAlert, { className: "size-3.5 shrink-0 text-destructive" })
            : createElement(PypsaIcon, { className: "size-3.5 shrink-0 text-muted-foreground" }),
      status: n.state === "converting" ? "active" : n.state === "failed" ? "failed" : undefined,
      title:
        n.state === "failed" ? (n.error ?? n.path) : n.state === "converting" ? n.path : undefined,
      note:
        n.state === "converting"
          ? "Converting…"
          : n.state === "failed"
            ? (n.error ?? "Conversion failed")
            : undefined,
      links: n.run_id ? [{ kind: "run", id: n.run_id }] : [],
    }),
    actions: (n, ctx): RowMenuItem[] =>
      ctx.canEdit && n.origin === "upload"
        ? [
            {
              label: "Delete",
              icon: Trash2,
              destructive: true,
              onSelect: () =>
                showDialog({
                  kind: "delete-network",
                  projectId: ctx.projectId,
                  path: n.path,
                  label: n.name,
                }),
            },
          ]
        : [],
    categoryActions: (ctx): RowMenuItem[] =>
      ctx.canEdit
        ? [
            {
              label: "Import network",
              icon: Upload,
              onSelect: () => showDialog({ kind: "upload-network", projectId: ctx.projectId }),
            },
          ]
        : [],
  },
} as const satisfies TabKind<NetworkDescriptor, NetworkDescriptor, NetworkEntry, NetworkGroupSource>
