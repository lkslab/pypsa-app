/**
 * Report-level "Swap network...": repoints every `::plot` directive from one
 * referenced network to another, in the one transaction `useReportDoc`'s own
 * `swapNetwork` applies to the live editor. Self-contained like every other
 * app dialog (`DialogRequest` carries only `reportId`), so it fetches the
 * report through its own `useReportDoc` call rather than reaching across
 * `AppDialogs`' mount boundary for the one already open behind it.
 */
import { useEffect, useMemo, useState } from "react"
import { Loader2 } from "lucide-react"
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
import { plotNetworks } from "./swap-network"
import { useReportDoc } from "./use-report-doc"

export function SwapNetworkDialog({
  reportId,
  open,
  onOpenChange,
}: {
  reportId: string
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const { report, editor, swapNetwork } = useReportDoc(reportId)
  const projectId = report?.project_id

  const { data: networksList } = useNetworks(
    { filter_q: projectId ? projectFilterQ(projectId) : undefined, limit: 100 },
    !!projectId,
  )
  const projectNetworks = useMemo(() => networksList?.data ?? [], [networksList])
  const nameById = useMemo(
    () => new Map(projectNetworks.map((n) => [n.id, n.name || n.filename])),
    [projectNetworks],
  )

  // Read fresh on every render rather than memoized on the editor's own
  // identity: the editor is created once per report arrival and never
  // re-created while this dialog is open, so its identity alone is already
  // the right memo key.
  const referenced = useMemo(() => (editor ? plotNetworks(editor) : []), [editor])
  const soleFrom = referenced.length === 1 ? referenced[0] : undefined
  // The project's own network list resolves almost every reference; a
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

  const ready = !!report && !!editor
  const canApply = !!from && !!to && from !== to

  const apply = () => {
    if (!canApply) return
    swapNetwork(from, to)
    onOpenChange(false)
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Swap network</DialogTitle>
          <DialogDescription>
            Repoints every plot in this report from one network to another.
          </DialogDescription>
        </DialogHeader>
        {!ready ? (
          <div className="flex justify-center py-6">
            <Loader2 className="size-4 animate-spin text-muted-foreground" />
          </div>
        ) : referenced.length === 0 ? (
          <p className="text-sm text-muted-foreground">This report has no plots to swap.</p>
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
                Swap
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  )
}
