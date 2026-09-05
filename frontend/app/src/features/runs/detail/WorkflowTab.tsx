import { useMemo } from "react"
import { Empty, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { ErrorState } from "@/components/list-rows"
import { ScrollArea } from "@/components/ui/scroll-area"
import { AppTable } from "@/components/data-table/app-table"
import type { DataTableColumnDef } from "@/components/niko-table/types"
import { TableSkeleton } from "@/components/skeletons"
import { useRunWorkflow } from "@/lib/api/queries"
import { ruleColumns } from "../workflow-table"
import { errorLine } from "./workflow-errors"

interface WorkflowData {
  rules?: unknown[]
  rulegraph?: unknown
  errors?: unknown[]
}

const NO_RULES: Record<string, unknown>[] = []

export function WorkflowTab({ runId, live }: { runId: string; live: boolean }) {
  const { data, isLoading, error, refetch } = useRunWorkflow(runId, live)
  const wf = (data ?? {}) as WorkflowData
  const rules = Array.isArray(wf.rules) ? (wf.rules as Record<string, unknown>[]) : NO_RULES

  const columns = useMemo(() => ruleColumns(rules), [rules])
  const tableColumns = useMemo<DataTableColumnDef<Record<string, unknown>>[]>(
    () =>
      columns.map((c) => ({
        id: c,
        header: () => <span className="font-mono text-xs">{c}</span>,
        cell: ({ row }) => <span className="font-mono text-xs">{String(row.original[c] ?? "")}</span>,
      })),
    [columns],
  )

  if (isLoading)
    return (
      <div className="p-4">
        <TableSkeleton rows={6} columns={3} />
      </div>
    )
  if (error)
    return (
      <div className="p-6">
        <ErrorState error={error} onRetry={() => void refetch()} className="rounded-lg border p-6" />
      </div>
    )

  return (
    <ScrollArea className="h-full">
      <div className="flex flex-col gap-4 p-4">
        {wf.errors && wf.errors.length > 0 && (
          <div className="rounded-md border border-destructive/40 bg-destructive/10 p-3 text-sm">
            <div className="mb-1 font-medium text-destructive">Errors</div>
            <pre className="whitespace-pre-wrap font-mono text-xs">{wf.errors.map(errorLine).join("\n")}</pre>
          </div>
        )}
        {rules.length === 0 ? (
          <Empty className="border-0">
            <EmptyHeader>
              <EmptyTitle>No rules reported.</EmptyTitle>
            </EmptyHeader>
          </Empty>
        ) : typeof rules[0] === "object" && rules[0] !== null ? (
          <AppTable<Record<string, unknown>> columns={tableColumns} data={rules} />
        ) : (
          <ul className="list-inside list-disc font-mono text-sm">
            {rules.map((rule, i) => (
              <li key={i}>{String(rule)}</li>
            ))}
          </ul>
        )}
      </div>
    </ScrollArea>
  )
}
