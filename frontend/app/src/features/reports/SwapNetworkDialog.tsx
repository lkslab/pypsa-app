/**
 * Report-level "Swap network...": repoints every `::plot` directive from one
 * referenced network to another. `plotNetworks` and `swap` are handed over by
 * the report's own open tab (see `stores/dialogs.ts`'s `swapNetwork` request),
 * already bound to the live editor on screen, so applying here goes through
 * that exact instance - Ctrl+Z and the tab's existing autosave debounce just
 * work, no separate save path of this dialog's own.
 */
import { useEffect, useMemo, useState } from "react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Field, FieldLabel } from "@/components/ui/field"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { projectFilterQ, useNetwork, useNetworks } from "@/lib/api/queries"

export function SwapNetworkDialog({
  projectId,
  plotNetworks: referenced,
  swap,
  open,
  onOpenChange,
}: {
  projectId: string
  /** The document's distinct plot network ids, in order, as the caller's editor sees them. */
  plotNetworks: string[]
  /** Applies the swap to the caller's own editor. Returns how many nodes changed. */
  swap: (from: string, to: string) => number
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const { data: networksList } = useNetworks({ filter_q: projectFilterQ(projectId), limit: 100 })
  const projectNetworks = useMemo(() => networksList?.data ?? [], [networksList])
  const nameById = useMemo(
    () => new Map(projectNetworks.map((n) => [n.id, n.name || n.filename])),
    [projectNetworks],
  )

  const soleFrom = referenced.length === 1 ? referenced[0] : undefined
  // The project's own network list resolves almost every reference. A
  // network the report points at but that list doesn't carry (deleted,
  // foreign) gets one direct-by-id attempt before falling back to the raw id.
  const unresolvedSole = soleFrom && !nameById.has(soleFrom) ? soleFrom : undefined
  const { data: resolvedSole } = useNetwork(unresolvedSole)
  const labelFor = (id: string) =>
    nameById.get(id) ?? (id === unresolvedSole ? (resolvedSole?.name || resolvedSole?.filename) : undefined) ?? id

  const [from, setFrom] = useState("")
  const [to, setTo] = useState("")

  // Preselects the sole referenced network once it's known, without fighting
  // a deliberate later change back to no selection.
  useEffect(() => {
    if (soleFrom) setFrom((prev) => prev || soleFrom)
  }, [soleFrom])

  const canApply = !!from && !!to && from !== to

  const apply = () => {
    if (!canApply) return
    // `swap` returns how many `::plot` nodes it rewrote. 0 means the editor
    // moved out from under this dialog (a save's conflict adoption replaced
    // the document, or the editor was torn down) between opening the dialog
    // and clicking Swap, not that the swap silently succeeded.
    const changed = swap(from, to)
    if (changed === 0) {
      toast.error("Nothing to swap — the report changed")
    }
    onOpenChange(false)
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent size="md">
        <DialogHeader>
          <DialogTitle>Swap network</DialogTitle>
          <DialogDescription>
            Repoints every plot in this report from one network to another.
          </DialogDescription>
        </DialogHeader>
        {referenced.length === 0 ? (
          <>
            <p className="text-sm text-muted-foreground">This report has no plots to swap.</p>
            <DialogFooter>
              <DialogClose render={<Button variant="outline" className="min-w-24" />}>Close</DialogClose>
            </DialogFooter>
          </>
        ) : (
          <form
            onSubmit={(e) => {
              e.preventDefault()
              apply()
            }}
            className="flex flex-col gap-4"
          >
            <Field>
              <FieldLabel htmlFor="swap-network-from">From</FieldLabel>
              <Select value={from} onValueChange={(v) => v && setFrom(v)}>
                <SelectTrigger id="swap-network-from" aria-label="From network" className="w-full">
                  {/* A function child, not the registered-items lookup `SelectValue`
                      falls back to otherwise: a value this dialog preselects itself
                      (never opened by the user, so its item never registered) would
                      show the raw id instead of the resolved label. */}
                  <SelectValue placeholder="Select a network">
                    {(value: string | null) => (value ? labelFor(value) : undefined)}
                  </SelectValue>
                </SelectTrigger>
                <SelectContent>
                  {referenced.map((id) => (
                    <SelectItem key={id} value={id}>
                      {labelFor(id)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </Field>
            <Field>
              <FieldLabel htmlFor="swap-network-to">To</FieldLabel>
              <Select value={to} onValueChange={(v) => v && setTo(v)}>
                <SelectTrigger id="swap-network-to" aria-label="To network" className="w-full">
                  <SelectValue placeholder="Select a network">
                    {(value: string | null) => (value ? (nameById.get(value) ?? value) : undefined)}
                  </SelectValue>
                </SelectTrigger>
                <SelectContent>
                  {projectNetworks.map((n) => (
                    <SelectItem key={n.id} value={n.id} disabled={n.id === from}>
                      {n.name || n.filename}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </Field>
            <DialogFooter>
              <DialogClose render={<Button variant="outline" className="min-w-24" />}>Cancel</DialogClose>
              <Button type="submit" className="min-w-24" disabled={!canApply}>
                Swap network
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  )
}
