/**
 * The map lens' two chrome chips, the carrier switcher that drives which bus
 * carrier the payload draws, and the selection counter that shows what a
 * click, shift-click or lasso has caught so far.
 */
import { X } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import type { MapGeoResponse } from "@/lib/api/client"

export function CarrierChip({
  carriers,
  value,
  onChange,
}: {
  carriers: MapGeoResponse["carriers"]
  value: string
  onChange: (c: string) => void
}) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger render={<Button variant="outline" size="sm" />}>
        {value || "Select carrier"}
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start">
        {carriers.map((c) => (
          <DropdownMenuItem key={c.name} onClick={() => onChange(c.name)}>
            <span className="font-medium">{c.name}</span>
            <span className="ml-auto text-xs text-muted-foreground">
              {c.buses} buses · {c.branches} branches
            </span>
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

export function SelectionChip({ count, onClear }: { count: number; onClear: () => void }) {
  if (count === 0) return null
  return (
    <Badge variant="secondary" className="h-7 gap-1.5 rounded-full px-2.5 text-xs">
      {count} selected
      <button
        type="button"
        aria-label="Clear"
        onClick={onClear}
        className="rounded-full p-0.5 hover:bg-foreground/10"
      >
        <X className="size-3" />
      </button>
    </Badge>
  )
}
