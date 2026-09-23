import type { ComponentType, ReactNode } from "react"
import type { UseQueryResult } from "@tanstack/react-query"
import { FileText, Play } from "lucide-react"
import { PypsaIcon } from "@/components/PypsaIcon"
import { RunStatusDot } from "@/components/run-status"
import type { NetworkResponse, ReportResponse, RunResponse } from "@/lib/api/client"
import { useNetwork, useReport, useRun } from "@/lib/api/queries"
import { runPath } from "@/lib/open"
import { runLabel } from "@/lib/run-label"
import type { TabDescriptor } from "@/stores/tabs"
import { NetworkCard, ReportCard, RunCard } from "./cards"

export type RefKind = "run" | "network" | "report"

/** The three entity kinds an inline `:kind{id="…"}` reference can name, shared with the
 *  report editor's tokenizer (`entity-ref-node.ts`) and the assistant chat's
 *  (`remark-entity-refs.ts`) so the kind grammar lives in one place. */
export const REF_KINDS: readonly RefKind[] = ["run", "network", "report"]

export function isRefKind(s: string): s is RefKind {
  return (REF_KINDS as readonly string[]).includes(s)
}

/**
 * Where a resolved reference opens. A tab target becomes a workspace tab in
 * the active project. A page target (a run) navigates straight to its own
 * address instead, since it isn't gated by project membership the way a tab is.
 */
export type RefTarget =
  | { kind: "tab"; descriptor(id: string): TabDescriptor }
  | { kind: "page"; path(projectId: string, id: string): string }

/**
 * Everything a reference chip needs to resolve, label and render one kind of
 * entity. The query that fetches it, how to check it belongs to the active
 * project, its inline label and icon, where it opens, and its hover-card body.
 */
export interface RefKindSpec<T> {
  noun: string
  useEntity(id: string): UseQueryResult<T>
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
  Icon: (r) => (r ? <RunStatusDot status={r.status} className="size-3" /> : <Play className="size-3" />),
  target: { kind: "page", path: runPath },
  Card: RunCard,
}

const network: RefKindSpec<NetworkResponse> = {
  noun: "Network",
  useEntity: useNetwork,
  projectId: (n) => n.project_id,
  label: (n) => n.name || n.filename,
  Icon: () => <PypsaIcon className="size-3.5" />,
  target: { kind: "tab", descriptor: (id) => ({ kind: "network", networkId: id }) },
  Card: NetworkCard,
}

const report: RefKindSpec<ReportResponse> = {
  noun: "Report",
  useEntity: useReport,
  projectId: (r) => r.project_id,
  label: (r) => r.name,
  Icon: () => <FileText className="size-3.5" />,
  target: { kind: "tab", descriptor: (id) => ({ kind: "report", reportId: id }) },
  Card: ReportCard,
}

interface EntityByKind {
  run: RunResponse
  network: NetworkResponse
  report: ReportResponse
}

export const KINDS: { [K in RefKind]: RefKindSpec<EntityByKind[K]> } = { run, network, report }
