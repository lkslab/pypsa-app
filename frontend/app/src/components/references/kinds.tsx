import { useMemo, type ComponentType, type ReactNode } from "react"
import type { UseQueryResult } from "@tanstack/react-query"
import { RunStatusDot } from "@/components/run-status"
import type { NetworkEntry, ReportResponse, RunResponse } from "@/lib/api/client"
import { useProjectNetworks, useReport, useRun } from "@/lib/api/queries"
import { decodeRefId } from "@/lib/network-path"
import { runLabel } from "@/lib/run-label"
import { KINDS as TAB_KINDS, useTabStore, type TabDescriptor, type TabKindId } from "@/workspace"
import { NetworkCard, ReportCard, RunCard } from "./cards"

type RefTabKind = Extract<(typeof TAB_KINDS)[TabKindId], { references: true }>
export type RefKind = RefTabKind["id"]

/** The entity kinds an inline `:kind{id="…"}` reference can name, shared with the
 *  report editor's tokenizer (`entity-ref-node.ts`) and the assistant chat's
 *  (`remark-entity-refs.ts`) so the kind grammar lives in one place. */
export const REF_KINDS: readonly RefKind[] = Object.values(TAB_KINDS)
  .filter((k): k is RefTabKind => k.references)
  .map((k) => k.id)

export function isRefKind(s: string): s is RefKind {
  return (REF_KINDS as readonly string[]).includes(s)
}

/** Where a resolved reference opens, a workspace tab in the active project. */
export type RefTarget = { kind: "tab"; descriptor(id: string, projectId: string): TabDescriptor }

/** What a chip reads off an entity lookup: the entity once found, and whether the lookup is still out. */
export type RefQuery<T> = Pick<UseQueryResult<T>, "data" | "isPending">

/**
 * Everything a reference chip needs to resolve, label and render one kind of
 * entity. The query that fetches it, how to check it belongs to the active
 * project, its inline label and icon, where it opens, and its hover-card body.
 */
export interface RefKindSpec<T> {
  noun: string
  /** Replaces "<noun> <id> not found" for kinds whose id is no use to a reader (a path). */
  missingLabel?: string
  useEntity(id: string): RefQuery<T>
  projectId(entity: T): string
  label(entity: T): string
  Icon(entity: T | undefined): ReactNode
  target: RefTarget
  Card: ComponentType<{ entity: T }>
}

const run: RefKindSpec<RunResponse> = {
  noun: "Run",
  useEntity: useRun,
  projectId: (r) => r.project_id,
  label: (r) => r.configfile ?? runLabel(undefined, r.workflow),
  Icon: (r) => (r ? <RunStatusDot status={r.status} cancelling={r.cancelling} className="size-3" /> : <TAB_KINDS.run.Icon className="size-3" />),
  target: { kind: "tab", descriptor: (id, projectId) => ({ kind: "run", runId: id, projectId }) },
  Card: RunCard,
}

/** A listing entry placed in the project whose listing it came from. */
export type NetworkRefEntity = NetworkEntry & { projectId: string }

/**
 * A network reference's id is its record path, percent-escaped by the backend for
 * `%`, `"` and newline. The path is looked up in the active project's listing,
 * which every network read is scoped to anyway.
 */
function useNetworkRef(id: string): RefQuery<NetworkRefEntity> {
  const projectId = useTabStore((s) => s.activeProjectId) ?? undefined
  const { data, isPending } = useProjectNetworks(projectId)
  const path = decodeRefId(id)
  const entry = data?.data.find((n) => n.path === path)
  const entity = useMemo(() => (entry && projectId ? { ...entry, projectId } : undefined), [entry, projectId])
  return { data: entity, isPending: !!projectId && isPending }
}

const network: RefKindSpec<NetworkRefEntity> = {
  noun: "Network",
  missingLabel: "Network missing",
  useEntity: useNetworkRef,
  projectId: (n) => n.projectId,
  label: (n) => n.name,
  Icon: () => <TAB_KINDS.network.Icon className="size-3.5" />,
  target: { kind: "tab", descriptor: (id, projectId) => ({ kind: "network", path: decodeRefId(id), projectId }) },
  Card: NetworkCard,
}

const report: RefKindSpec<ReportResponse> = {
  noun: "Report",
  useEntity: useReport,
  projectId: (r) => r.project_id,
  label: (r) => r.name,
  Icon: () => <TAB_KINDS.report.Icon className="size-3.5" />,
  target: { kind: "tab", descriptor: (id, projectId) => ({ kind: "report", reportId: id, projectId }) },
  Card: ReportCard,
}

interface EntityByKind {
  run: RunResponse
  network: NetworkRefEntity
  report: ReportResponse
}

export const KINDS: { [K in RefKind]: RefKindSpec<EntityByKind[K]> } = { run, network, report }
