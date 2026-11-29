/**
 * The Sessions page, the console's session list, filterable by batch and
 * status through URL search params, with the New session entry point.
 */
import { useMemo, useState } from "react"
import { Plus } from "lucide-react"
import { useNavigate, useSearchParams } from "react-router"
import { Header } from "@/components/shell/Header"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import type { SessionRow } from "@/lib/api/client"
import { useSessions } from "@/lib/api/queries"
import { NewSessionDialog } from "./NewSessionDialog"

const ALL = "__all__"
const OWNER_PREFIX_LENGTH = 8

/** "1500" -> "1.5k", "2500000" -> "2.5M". Below 1000 renders as-is. */
function compact(n: number): string {
  const abs = Math.abs(n)
  const trim = (s: string) => s.replace(/\.0$/, "")
  if (abs >= 1_000_000) return `${trim((n / 1_000_000).toFixed(1))}M`
  if (abs >= 1_000) return `${trim((n / 1_000).toFixed(1))}k`
  return String(n)
}

const RELATIVE_UNITS: [label: string, seconds: number][] = [
  ["y", 365 * 24 * 3600],
  ["mo", 30 * 24 * 3600],
  ["d", 24 * 3600],
  ["h", 3600],
  ["m", 60],
]

/** "3d ago", "just now" under a minute. A missing or unparsable timestamp is "–". */
function relative(iso: string | null): string {
  if (!iso) return "–"
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return "–"
  const seconds = (Date.now() - date.getTime()) / 1000
  if (seconds < 45) return "just now"
  for (const [label, size] of RELATIVE_UNITS) {
    if (seconds >= size) return `${Math.floor(seconds / size)}${label} ago`
  }
  return "just now"
}

/** Distinct, sorted non-null values of one field across an unfiltered row set. */
function distinctValues(rows: SessionRow[] | undefined, field: "batch" | "status"): string[] {
  const values = new Set<string>()
  for (const row of rows ?? []) {
    const value = row[field]
    if (value) values.add(value)
  }
  return Array.from(values).sort()
}

export function SessionsPage() {
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const [newSessionOpen, setNewSessionOpen] = useState(false)

  const batch = searchParams.get("batch") ?? undefined
  const status = searchParams.get("status") ?? undefined

  // The unfiltered list backs the filter Selects' option lists, so choosing one
  // filter never shrinks what the other offers.
  const { data: allSessions } = useSessions()
  const { data: sessions, isPending } = useSessions({ batch, status })

  const batchOptions = useMemo(() => distinctValues(allSessions, "batch"), [allSessions])
  const statusOptions = useMemo(() => distinctValues(allSessions, "status"), [allSessions])

  const setFilter = (key: "batch" | "status", value: string) => {
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev)
      if (value === ALL) next.delete(key)
      else next.set(key, value)
      return next
    })
  }

  const batchItems = [{ value: ALL, label: "All batches" }, ...batchOptions.map((b) => ({ value: b, label: b }))]
  const statusItems = [
    { value: ALL, label: "All statuses" },
    ...statusOptions.map((s) => ({ value: s, label: s })),
  ]

  return (
    <div className="flex h-full flex-col">
      <Header breadcrumb="Sessions">
        <Button size="sm" onClick={() => setNewSessionOpen(true)}>
          <Plus className="size-4" />
          New session
        </Button>
      </Header>
      <div className="flex items-center gap-2 border-b border-border px-3 py-2">
        <Select value={batch ?? ALL} onValueChange={(v) => v && setFilter("batch", v)} items={batchItems}>
          <SelectTrigger aria-label="Batch" size="sm">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {batchItems.map((item) => (
              <SelectItem key={item.value} value={item.value} className={item.value === ALL ? "" : "font-mono"}>
                {item.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select value={status ?? ALL} onValueChange={(v) => v && setFilter("status", v)} items={statusItems}>
          <SelectTrigger aria-label="Status" size="sm">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {statusItems.map((item) => (
              <SelectItem key={item.value} value={item.value}>
                {item.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Badge variant="outline" className="ml-auto">
          {sessions?.length ?? 0} session{sessions?.length === 1 ? "" : "s"}
        </Badge>
      </div>
      <div className="flex-1 overflow-auto">
        {isPending ? (
          <p className="p-4 text-sm text-muted-foreground">Loading sessions…</p>
        ) : sessions && sessions.length > 0 ? (
          <table className="w-full text-sm whitespace-nowrap">
            <thead className="sticky top-0 bg-canvas text-xs text-muted-foreground">
              <tr className="border-b border-border">
                <th className="px-3 py-2 text-left font-medium">Session</th>
                <th className="px-3 py-2 text-left font-medium">Status</th>
                <th className="px-3 py-2 text-left font-medium">Owner</th>
                <th className="px-3 py-2 text-left font-medium">Model</th>
                <th className="px-3 py-2 text-right font-medium">Turns</th>
                <th className="px-3 py-2 text-right font-medium">Tokens in/out</th>
                <th className="px-3 py-2 text-left font-medium">Last activity</th>
                <th className="px-3 py-2 text-left font-medium">Batch</th>
              </tr>
            </thead>
            <tbody>
              {sessions.map((session) => (
                <tr
                  key={session.id}
                  className="cursor-pointer border-b border-border last:border-0 hover:bg-muted/50"
                  onClick={() => navigate(`/sessions/${session.id}`)}
                >
                  <td className="px-3 py-2">
                    {session.name ?? <span className="font-mono text-xs">{session.id}</span>}
                  </td>
                  <td className="px-3 py-2">
                    {session.status ?? <span className="text-muted-foreground">ad hoc</span>}
                  </td>
                  <td className="px-3 py-2 font-mono text-xs" title={session.owner_hash ?? undefined}>
                    {session.owner_hash ? session.owner_hash.slice(0, OWNER_PREFIX_LENGTH) : "–"}
                  </td>
                  <td className="px-3 py-2 font-mono text-xs">{session.model ?? "–"}</td>
                  <td className="px-3 py-2 text-right">{session.turns}</td>
                  <td className="px-3 py-2 text-right font-mono text-xs">
                    {compact(session.input_tokens)}/{compact(session.output_tokens)}
                  </td>
                  <td className="px-3 py-2 text-muted-foreground">{relative(session.last_activity)}</td>
                  <td className="px-3 py-2 font-mono text-xs">{session.batch ?? "–"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <p className="p-4 text-sm text-muted-foreground">No sessions yet.</p>
        )}
      </div>
      <NewSessionDialog open={newSessionOpen} onOpenChange={setNewSessionOpen} />
    </div>
  )
}
