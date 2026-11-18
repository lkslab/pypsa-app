/** "N hidden figures" with one Restore menu listing them; editors only get the menu. */
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import type { Board } from "@/lib/api/types"

export function HiddenLine({
  hidden,
  onRestore,
}: {
  hidden: Board["hidden"]
  /** Absent for a viewer: the line then only counts. */
  onRestore?: (slug: string) => void
}) {
  if (hidden.length === 0) return null
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 p-2 text-sm text-muted-foreground">
      <span>
        {hidden.length} hidden {hidden.length === 1 ? "figure" : "figures"}
      </span>
      {onRestore && (
        <DropdownMenu>
          <DropdownMenuTrigger
            render={
              <Button type="button" variant="outline" size="sm" className="max-md:min-h-11" />
            }
          >
            Restore
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start">
            {hidden.map((h) => (
              <DropdownMenuItem key={h.slug} onClick={() => onRestore(h.slug)}>
                {h.title}
              </DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>
      )}
    </div>
  )
}
