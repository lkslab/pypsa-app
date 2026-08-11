import { FileText, MoreHorizontal, Plus } from "lucide-react"
import { ScrollArea } from "@/components/ui/scroll-area"
import { Empty, ErrorState, Row, TitleAction } from "@/components/list-rows"
import { NETWORK_NAME_LOOKUP, useAllReports, useNetworks } from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"
import { openTab, useFocusedTab } from "@/stores/tabs"
import { createReport } from "./create"

/** Dock header actions for the reports tool. */
export function ReportsToolActions() {
  const { readOnly } = useAuth()
  return (
    <>
      <TitleAction
        label="New report"
        icon={Plus}
        disabled={readOnly}
        onClick={() => void createReport()}
      />
      <TitleAction
        label="Show all reports"
        icon={MoreHorizontal}
        onClick={() => openTab({ kind: "reports" })}
      />
    </>
  )
}

/**
 * The networks a report is about, as a row subtitle and a full tooltip. Ids the
 * lookup does not cover (deleted, or past its cap) are dropped rather than shown raw.
 */
export function networkSummary(ids: string[], names: Map<string, string>) {
  const resolved = ids.map((id) => names.get(id)).filter((n): n is string => !!n)
  if (!resolved.length) return { subtitle: undefined, title: undefined }
  const rest = resolved.length - 2
  return {
    subtitle: resolved.slice(0, 2).join(", ") + (rest > 0 ? ` +${rest}` : ""),
    title: resolved.join(", "),
  }
}

/** Every readable report, newest first. */
export default function ReportsTool() {
  const focused = useFocusedTab()
  const activeId = focused?.desc.kind === "report" ? focused.desc.reportId : undefined
  const { data, isLoading, error, refetch } = useAllReports()
  const { data: networks } = useNetworks(NETWORK_NAME_LOOKUP)
  const names = new Map((networks?.data ?? []).map((n) => [n.id, n.name || n.filename]))

  return (
    <ScrollArea className="h-full">
      <div className="pb-2">
        {isLoading && <Empty>Loading…</Empty>}
        {error && <ErrorState error={error} onRetry={refetch} />}
        {!isLoading && !error && !data?.length && <Empty>No reports yet.</Empty>}
        {data?.map((r) => {
          const { subtitle, title } = networkSummary(r.network_ids, names)
          return (
            <Row
              key={r.id}
              active={r.id === activeId}
              // Single click previews, double click keeps the tab.
              onClick={() => openTab({ kind: "report", reportId: r.id }, { preview: true })}
              onDoubleClick={() => openTab({ kind: "report", reportId: r.id })}
              icon={<FileText className="size-3.5 shrink-0 text-muted-foreground" />}
              label={r.name}
              subtitle={subtitle}
              title={title}
            />
          )
        })}
      </div>
    </ScrollArea>
  )
}
