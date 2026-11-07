import { Globe } from "lucide-react"
import { Badge } from "@/components/ui/badge"

/** The project primary cell: instance-visible glyph, name, path and the missing-directory badge. */
export function ProjectNameCell({
  project,
  showVisibility,
}: {
  project: {
    name: string
    path?: string | null
    path_missing?: boolean
    instance_visible?: boolean
  }
  showVisibility: boolean
}) {
  return (
    <div className="flex items-center gap-2">
      {showVisibility && project.instance_visible && (
        <Globe
          className="size-3.5 shrink-0 text-muted-foreground"
          aria-label="Visible to everyone on this instance"
        />
      )}
      <div className="min-w-0">
        <div className="truncate font-medium">{project.name}</div>
        {/* Shows the path, the only thing telling apart two checkouts of the same workflow. */}
        {project.path && (
          <div className="truncate font-mono text-xs text-muted-foreground">{project.path}</div>
        )}
      </div>
      {/* Registered directories can be moved or removed outside the app. */}
      {project.path_missing && <Badge variant="destructive">directory missing</Badge>}
    </div>
  )
}
