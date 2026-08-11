import { useMemo } from "react"
import { MousePointerClick, X } from "lucide-react"
import { Button } from "@/components/ui/button"
import { ScrollArea } from "@/components/ui/scroll-area"
import { Separator } from "@/components/ui/separator"
import { ComponentValue } from "@/components/ComponentValue"
import { useComponentData } from "@/lib/api/queries"
import { getComponentSpec, groupFields } from "@/lib/registry/components"
import { useCarrierColors } from "@/lib/registry/carriers"
import type { Selection } from "@/stores/workspace"

interface Props {
  networkId: string
  selection: Selection | null
  onClose: () => void
}

export function Inspector({ networkId, selection, onClose }: Props) {
  const { data, isFetching } = useComponentData(networkId, selection?.component, {
    name_eq: selection?.id,
    limit: 1,
  })
  const { colorFor } = useCarrierColors(networkId)

  // The id check rejects the previous selection's row, which react-query keeps
  // showing while the new one loads.
  const row = useMemo(() => {
    if (!data || !selection || data.index[0] !== selection.id) return null
    return Object.fromEntries(data.columns.map((c, ci) => [c, data.data[0][ci]]))
  }, [data, selection])

  if (!selection) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-2 p-6 text-center text-sm text-muted-foreground">
        <MousePointerClick className="size-6" />
        Select an element on the map or in a table to inspect it.
      </div>
    )
  }

  const spec = getComponentSpec(selection.component)
  const grouped = groupFields(spec, data?.columns ?? [])

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center gap-2 px-3 py-2">
        <spec.icon className="size-4 shrink-0 text-muted-foreground" />
        <div className="min-w-0 flex-1">
          <div className="truncate text-sm font-medium">{selection.id}</div>
          <div className="text-xs text-muted-foreground">{spec.name}</div>
        </div>
        <Button variant="ghost" size="icon" className="size-6" onClick={onClose}>
          <X className="size-3.5" />
        </Button>
      </div>
      <Separator />
      <ScrollArea className="min-h-0 flex-1">
        {row === null ? (
          <div className="p-4 text-sm text-muted-foreground">
            {data && !isFetching ? "Element not found." : "Loading…"}
          </div>
        ) : (
          <div className="flex flex-col gap-4 p-3">
            {grouped.map(([group, fields]) => (
              <div key={group}>
                <div className="mb-1 text-xs font-medium uppercase tracking-wide text-muted-foreground">
                  {group}
                </div>
                <div className="rounded-md border bg-card">
                  {fields.map((field) => (
                    <div
                      key={field}
                      className="flex items-start justify-between gap-3 border-b px-2.5 py-1.5 text-sm last:border-b-0"
                    >
                      <span className="shrink-0 font-mono text-xs text-muted-foreground">{field}</span>
                      <span className="text-right">
                        <ComponentValue
                          column={field}
                          value={row[field]}
                          dtype={data?.dtypes[field]}
                          colorFor={colorFor}
                        />
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            ))}
          </div>
        )}
      </ScrollArea>
    </div>
  )
}
