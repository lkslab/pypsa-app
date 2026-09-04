import { useState } from "react"
import { Check } from "lucide-react"
import { PypsaIcon } from "@/components/PypsaIcon"
import { Empty, ErrorState, Row } from "@/components/list-rows"
import { SearchInput } from "@/components/list-controls"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { ScrollArea } from "@/components/ui/scroll-area"
import { NETWORK_NAME_LOOKUP, useNetworks } from "@/lib/api/queries"

/**
 * Pick the networks a report is about. Clicking toggles, so attaching several for
 * a comparison is one dialog rather than one trip each.
 */
export function AttachNetworksDialog({
  open,
  onOpenChange,
  attached,
  onToggle,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  attached: string[]
  onToggle: (networkId: string) => void
}) {
  const [search, setSearch] = useState("")
  const { data, isLoading, error, refetch } = useNetworks(NETWORK_NAME_LOOKUP)
  const term = search.trim().toLowerCase()
  const networks = (data?.data ?? []).filter((n) =>
    !term || `${n.name ?? ""} ${n.filename}`.toLowerCase().includes(term),
  )

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="md:max-w-md">
        <DialogHeader>
          <DialogTitle>Networks in this report</DialogTitle>
        </DialogHeader>
        <SearchInput
          placeholder="Search networks…"
          value={search}
          onChange={setSearch}
          autoFocus
        />
        <ScrollArea className="-mx-6 h-72">
          {isLoading && <Empty>Loading…</Empty>}
          {error && <ErrorState error={error} onRetry={() => void refetch()} />}
          {!isLoading && !error && !networks.length && <Empty>No networks match.</Empty>}
          {networks.map((n) => (
            <Row
              key={n.id}
              onClick={() => onToggle(n.id)}
              icon={<PypsaIcon className="size-3.5 shrink-0 text-muted-foreground" />}
              label={n.name || n.filename}
              title={n.filename}
              trailing={attached.includes(n.id) ? <Check className="size-3.5" /> : undefined}
            />
          ))}
        </ScrollArea>
        <DialogFooter>
          <DialogClose render={<Button variant="outline" className="min-w-24" />}>
            Done
          </DialogClose>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
